data "aws_route53_zone" "prcdrop" {
  name         = "prcdrop.me."
  private_zone = false
}

resource "aws_eip" "backend" {
  domain = "vpc"

  tags = {
    Name = "prcdrop-api"
  }
}

resource "aws_eip_association" "backend" {
  allocation_id = aws_eip.backend.id
  instance_id   = aws_instance.backend.id
}

resource "aws_route53_record" "api" {
  zone_id         = data.aws_route53_zone.prcdrop.zone_id
  name            = "api.prcdrop.me"
  type            = "A"
  ttl             = 300
  records         = [aws_eip.backend.public_ip]
  allow_overwrite = true
}
