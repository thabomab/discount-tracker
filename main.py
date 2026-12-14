import os
import re
import logging
import time
import random
import json
import stat
import uuid
from urllib.parse import urlparse

from dotenv import load_dotenv
load_dotenv()

import resend
from resend.exceptions import ResendError
import requests
from bs4 import BeautifulSoup
from flask import Flask, request, jsonify
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func
from celery import group
from celery.exceptions import MaxRetriesExceededError

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

# Local imports
from celery_config import make_celery
from logger_config import configure_logging

# --- 1. INITIALIZATION ---
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": ["https://prcdrop.me", "https://www.prcdrop.me"]}})

db_path = os.path.join(BASE_DIR, 'instance', 'prcdrop.db')
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL', f'sqlite:///{db_path}?timeout=30')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Celery Configuration
app.config['broker_url'] = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379/0')
app.config['result_backend'] = os.getenv('CELERY_RESULT_BACKEND', 'redis://localhost:6379/0')
app.config['broker_connection_retry_on_startup'] = True

# Resend Configuration
resend.api_key = os.getenv('RESEND_API_KEY')
API_BASE_URL = os.getenv('API_BASE_URL', 'https://api.prcdrop.me')

db = SQLAlchemy(app)
celery = make_celery(app)
configure_logging()

# --- 2. CHROME DRIVER PATH RESOLUTION ---
try:
    logging.info("Resolving ChromeDriver binary path...")
    driver_path = ChromeDriverManager().install()
    if "THIRD_PARTY_NOTICES" in driver_path:
        driver_path = driver_path.replace("THIRD_PARTY_NOTICES.chromedriver", "chromedriver")

    st = os.stat(driver_path)
    os.chmod(driver_path, st.st_mode | stat.S_IEXEC)
    CHROME_DRIVER_PATH = driver_path
except Exception as e:
    logging.error(f"ChromeDriver Init Failed: {e}")
    CHROME_DRIVER_PATH = None

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
]

# --- 3. MODELS ---
class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(500), unique=True, nullable=False)
    current_price = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime(timezone=True), server_default=func.now())
    subscribers = db.relationship('Subscriber', backref='product', lazy=True, cascade="all, delete-orphan")


class Subscriber(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    token = db.Column(db.String(100), unique=True, default=lambda: str(uuid.uuid4()))
    initial_price = db.Column(db.Float, default=0.0)
    status = db.Column(db.String(20), default='pending')
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'), nullable=False)
    joined_at = db.Column(db.DateTime(timezone=True), server_default=func.now())
    __table_args__ = (db.UniqueConstraint('email', 'product_id', name='_email_product_uc'),)


with app.app_context():
    os.makedirs(os.path.join(app.root_path, 'instance'), exist_ok=True)
    db.create_all()

# --- 4. DATA & PARSING HELPERS ---
def load_json(file_path):
    try:
        path = file_path if os.path.isabs(file_path) else os.path.join(BASE_DIR, file_path)
        with open(path, 'r') as file:
            return json.load(file)
    except Exception as e:
        logging.error(f"Error loading {file_path}: {e}")
        return {}


def parse_price(raw_text):
    """Consistent price parser shared across both Requests and Selenium stages."""
    if not raw_text:
        return None
    first_line = raw_text.split('\n')[0].strip()
    cleaned = re.sub(r'[^\d.]', '', first_line).strip('.')
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


selectors = load_json('price_selectors.json')

# --- 5. HYBRID SCRAPING ENGINE ---
def get_driver():
    if not CHROME_DRIVER_PATH:
        logging.error("ChromeDriver path is not available.")
        return None

    chrome_options = Options()
    chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument("--window-size=1920,1080")
    chrome_options.add_argument(f"user-agent={random.choice(USER_AGENTS)}")
    chrome_options.add_argument("--disable-blink-features=AutomationControlled")
    chrome_options.add_argument("--blink-settings=imagesEnabled=false")

    try:
        service = Service(CHROME_DRIVER_PATH)
        driver = webdriver.Chrome(service=service, options=chrome_options)
        driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        return driver
    except Exception as e:
        logging.error(f"Failed to start Chrome Driver: {e}")
        return None


def check_price(url):
    domain = urlparse(url).netloc.replace("www.", "")
    selector = selectors.get(domain)

    if not selector:
        logging.error(f"Missing CSS selector for {domain}")
        return None

    # --- STAGE 1: LIGHTWEIGHT REQUESTS ---
    try:
        headers = {"User-Agent": random.choice(USER_AGENTS)}
        resp = requests.get(url, headers=headers, timeout=12)

        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, 'html.parser')
            element = soup.select_one(selector)
            if element:
                price_val = parse_price(element.get_text(strip=True))
                if price_val is not None and price_val > 0:
                    logging.info(f"Requests success for {domain}: R{price_val:,.2f}")
                    return price_val
        else:
            logging.warning(f"Blocked by {domain} (Status {resp.status_code}), trying Selenium...")
    except Exception as e:
        logging.warning(f"Requests failed for {domain}: {e}")

    # --- STAGE 2: SELENIUM FALLBACK ---
    driver = get_driver()
    if not driver:
        return None

    try:
        driver.set_page_load_timeout(30)
        driver.get(url)

        element = WebDriverWait(driver, 20).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, selector))
        )

        raw_text = element.text.strip()
        logging.info(f"Found Raw Text on {domain}: {raw_text}")
        return parse_price(raw_text)

    except Exception as e:
        ts = int(time.time())
        try:
            driver.save_screenshot(f"debug_failed_{domain}_{ts}.png")
            with open(f"debug_source_{domain}_{ts}.html", "w") as f:
                f.write(driver.page_source)
        except Exception:
            pass
        logging.error(f"Full scrape failure for {url}: {e}")
        return None
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass


# --- 6. EMAIL LOGIC (RESEND + PRCDROP.ME) ---
def send_email(subject, text_content, receiver_email, product_url=None, token=None, status_type="drop"):
    if not resend.api_key:
        raise ValueError("Missing RESEND_API_KEY")

    if status_type == "confirm":
        header_color = "#1a73e8"
        status_title = "Tracking Confirmed ✅"
    elif status_type == "support":
        header_color = "#5f6368"
        status_title = "New Website Support Request"
    else:
        header_color = "#2e7d32"
        status_title = "Price Drop Alert! 📉"

    action_block = ""
    footer_block = ""
    plain_footer = ""

    if product_url:
        action_block = f"""
        <div style="text-align: center; margin-top: 30px;">
            <a href="{product_url}" style="background: {header_color}; color: white; padding: 12px 25px; text-decoration: none; border-radius: 5px; font-weight: bold;">View Store Page</a>
        </div>
        """
        plain_footer += f"\n\nView store page: {product_url}"

    if token:
        unsub_link = f"{API_BASE_URL}/unsubscribe/{token}"
        footer_block = f"""
        <hr style="margin-top: 30px; border: 0; border-top: 1px solid #eee;">
        <p style="text-align: center;">
            <a href="{unsub_link}" style="color: #888; font-size: 12px;">Unsubscribe from this price alert</a>
        </p>
        """
        plain_footer += f"\nUnsubscribe: {unsub_link}"

    html_content = f"""
    <html>
      <body style="font-family: Arial, sans-serif; padding: 20px;">
        <div style="max-width: 600px; margin: auto; border: 1px solid #eee; border-radius: 10px; overflow: hidden;">
            <div style="background-color: {header_color}; color: white; padding: 20px; text-align: center;">
                <h1 style="margin: 0;">PrcDrop</h1>
            </div>
            <div style="padding: 20px;">
                <h2>{status_title}</h2>
                <p>{text_content}</p>
                {action_block}
                {footer_block}
            </div>
        </div>
      </body>
    </html>
    """

    try:
        response = resend.Emails.send({
            "from": "PrcDrop Alerts <alerts@mail.prcdrop.me>",
            "to": [receiver_email],
            "subject": subject,
            "html": html_content,
            "text": f"{text_content}{plain_footer}",
        })
        logging.info(f"Resend email sent to {receiver_email}. ID: {response['id']}")
    except ResendError as e:
        logging.error(f"Resend API Failure sending to {receiver_email}: {e}")
    except Exception as e:
        logging.error(f"Unexpected Email Failure sending to {receiver_email}: {e}")


# --- 7. BACKGROUND TASKS ---
@celery.task(name='app.fetch_initial_price_task', bind=True, max_retries=2)
def fetch_initial_price_task(self, product_id, sub_id):
    with app.app_context():
        sub = Subscriber.query.get(sub_id)
        product = Product.query.get(product_id)
        if not sub or not product:
            return

        logging.info(f"Fetching initial price for Sub ID {sub_id}...")
        price = check_price(product.url)

        if price is not None and price > 0:
            product.current_price = price
            sub.initial_price = price
            sub.status = 'active'
            db.session.commit()
            send_email(
                "Tracking Confirmed",
                f"We are now tracking your item. Initial price: R{price:,.2f}",
                sub.email,
                product.url,
                sub.token,
                "confirm"
            )
            return f"Success: R{price:,.2f}"
        else:
            try:
                logging.warning(f"Retrying initial fetch for sub {sub_id}")
                raise self.retry(countdown=60)
            except MaxRetriesExceededError:
                logging.error(f"Initial fetch permanently failed for sub {sub_id}")
                sub.status = 'failed'
                db.session.commit()
                return f"Failed: Sub ID {sub_id}"


@celery.task(name='app.run_scheduled_checks')
def run_scheduled_checks():
    with app.app_context():
        products = Product.query.join(Subscriber).filter(Subscriber.status == 'active').distinct().all()
        job = group(process_single_product_task.s(p.id) for p in products)
        job.apply_async()
    logging.info("Dispatcher: Parallel batch launched.")


@celery.task(name='app.process_single_product_task', bind=True, max_retries=3)
def process_single_product_task(self, product_id):
    time.sleep(random.uniform(2, 15))

    with app.app_context():
        product = Product.query.get(product_id)
        if not product:
            return f"Product {product_id} not found."

        new_price = check_price(product.url)
        if new_price is None or new_price <= 0:
            try:
                logging.error(f"Scrape failed for Product {product_id}, retrying in 10 mins.")
                raise self.retry(countdown=600)
            except MaxRetriesExceededError:
                logging.error(f"Max retries exceeded for Product {product_id}.")
                return f"Failed scrape for Product {product_id}"

        for sub in product.subscribers:
            if sub.status == 'active' and new_price < sub.initial_price:
                logging.info(f"ALERT: Price drop for Product {product_id} ({sub.email})")
                send_email(
                    "Price Drop Alert!",
                    f"Good news! The price dropped from R{sub.initial_price:,.2f} to R{new_price:,.2f}.",
                    sub.email,
                    product.url,
                    sub.token,
                    "drop"
                )
                sub.status = 'drop'

        product.current_price = new_price
        db.session.commit()
        return f"Updated Product {product_id} to R{new_price:,.2f}"


# --- 8. ROUTES ---
@app.route('/')
@app.route('/status')
def home():
    return jsonify({
        "status": "online",
        "service": "PrcDrop API",
        "email_configured": bool(resend.api_key)
    }), 200


@app.route('/dashboard')
def dashboard():
    with app.app_context():
        total_products = Product.query.count()
        total_subs = Subscriber.query.count()
        active_subs = Subscriber.query.filter_by(status='active').count()
        failed_subs = Subscriber.query.filter_by(status='failed').count()
        products = Product.query.all()

        return f"""
        <html>
            <head>
                <title>PrcDrop | Admin Dashboard</title>
                <style>
                    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica; margin: 40px; background: #f4f7f6; }}
                    .stats-container {{ display: flex; gap: 20px; margin-bottom: 30px; }}
                    .card {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); flex: 1; text-align: center; }}
                    .card h3 {{ margin: 0; color: #666; font-size: 14px; text-transform: uppercase; }}
                    .card p {{ margin: 10px 0 0; font-size: 24px; font-weight: bold; color: #1a73e8; }}

                    table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 8px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
                    th, td {{ padding: 15px; text-align: left; border-bottom: 1px solid #eee; }}
                    th {{ background: #f8f9fa; color: #555; }}
                    tr:hover {{ background: #f1f1f1; }}

                    .status-active {{ color: #2e7d32; font-weight: bold; }}
                    .status-drop {{ color: #ed6c02; font-weight: bold; }}
                    .status-failed {{ color: #d32f2f; font-weight: bold; }}
                    .status-unsubscribed {{ color: #757575; }}
                </style>
            </head>
            <body>
                <h1>🚀 PrcDrop System Health</h1>

                <div class="stats-container">
                    <div class="card"><h3>Total Products</h3><p>{total_products}</p></div>
                    <div class="card"><h3>Total Subscribers</h3><p>{total_subs}</p></div>
                    <div class="card"><h3>Active Tracks</h3><p style="color: #2e7d32;">{active_subs}</p></div>
                    <div class="card"><h3>Failures</h3><p style="color: {'red' if failed_subs > 0 else '#1a73e8'}">{failed_subs}</p></div>
                </div>

                <table>
                    <thead>
                        <tr>
                            <th>ID</th>
                            <th>Domain</th>
                            <th>Current Price</th>
                            <th>Subscriber Status Breakdown</th>
                            <th>Created At</th>
                        </tr>
                    </thead>
                    <tbody>
                        {"".join([f'''
                            <tr>
                                <td>{p.id}</td>
                                <td>{urlparse(p.url).netloc.replace("www.", "")}</td>
                                <td>R{p.current_price:,.2f}</td>
                                <td>
                                    <span class="status-active">{sum(1 for s in p.subscribers if s.status == 'active')} Active</span>,
                                    <span class="status-failed">{sum(1 for s in p.subscribers if s.status == 'failed')} Failed</span>,
                                    <span class="status-drop">{sum(1 for s in p.subscribers if s.status == 'drop')} Dropped</span>,
                                    <span class="status-unsubscribed">{sum(1 for s in p.subscribers if s.status == 'unsubscribed')} Unsubscribed</span>
                                </td>
                                <td>{p.created_at.strftime('%Y-%m-%d')}</td>
                            </tr>
                        ''' for p in products])}
                    </tbody>
                </table>
                <p style="margin-top: 20px; color: #888; font-size: 12px;">Refreshed at: {time.strftime('%H:%M:%S')} SAST</p>
            </body>
        </html>
        """


@app.route('/track', methods=['POST'])
def track():
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    email = (data.get('email') or '').strip().lower()

    if not url or not email:
        return jsonify({"error": "URL and Email are required"}), 400

    domain = urlparse(url).netloc.replace("www.", "")
    if not domain or domain not in selectors:
        logging.info(f"Unsupported domain requested: {domain}")
        support_email = os.getenv('SUPPORT_EMAIL')
        if support_email and domain:
            send_email(
                "Website Support Request",
                f"A user requested price tracking support for: {domain}\nURL: {url}",
                support_email,
                status_type="support"
            )
        return jsonify({
            "message": "This website is not supported yet. We are working to add it within 24 hours—please check back soon!"
        }), 200

    product = Product.query.filter_by(url=url).first()
    if not product:
        product = Product(url=url)
        db.session.add(product)
        db.session.flush()

    existing = Subscriber.query.filter_by(email=email, product_id=product.id).first()
    if existing:
        if existing.status in ('pending', 'active'):
            return jsonify({"message": "Already tracking!"}), 200
        # Re-activate if previously dropped, unsubscribed, or failed
        existing.status = 'pending'
        existing.initial_price = 0.0
        db.session.commit()
        fetch_initial_price_task.delay(product.id, existing.id)
        return jsonify({"status": "pending", "message": "Tracking restarted, you will receive a confirmation email."}), 202

    new_sub = Subscriber(email=email, product_id=product.id)
    db.session.add(new_sub)
    db.session.commit()

    fetch_initial_price_task.delay(product.id, new_sub.id)
    return jsonify({"status": "pending", "message": "Tracking requested, you will receive a confirmation email."}), 202


@app.route('/reload-selectors', methods=['POST'])
def reload_selectors():
    global selectors
    updated = load_json('price_selectors.json')
    if not updated:
        return jsonify({"error": "Failed to reload selectors"}), 500
    selectors = updated
    logging.info("Selectors reloaded successfully.")
    return jsonify({"message": "Selectors reloaded successfully!"}), 200


@app.route('/my-tracks/<email>', methods=['GET'])
def get_my_tracks(email):
    results = db.session.query(Subscriber, Product).join(Product).filter(Subscriber.email == email.lower()).all()
    return jsonify([{
        "url": p.url,
        "status": s.status,
        "initial": s.initial_price,
        "current": p.current_price,
        "date": s.joined_at.strftime("%Y-%m-%d"),
        "token": s.token
    } for s, p in results]), 200


@app.route('/unsubscribe/<string:token>')
def unsubscribe(token):
    sub = Subscriber.query.filter_by(token=token).first_or_404()
    sub.status = 'unsubscribed'
    db.session.commit()
    return """
    <div style="font-family: sans-serif; text-align: center; margin-top: 50px;">
        <h2>Successfully Unsubscribed</h2>
        <p>You will no longer receive price alerts for this product.</p>
    </div>
    """, 200


@app.route('/api/untrack/<string:token>', methods=['POST'])
def api_untrack(token):
    """API endpoint to unsubscribe a user from a product."""
    sub = Subscriber.query.filter_by(token=token).first()
    if not sub:
        return jsonify({"error": "Subscription not found"}), 404

    sub.status = 'unsubscribed'
    db.session.commit()
    return jsonify({"message": "Successfully untracked product"}), 200


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)