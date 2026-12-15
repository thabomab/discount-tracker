variable "aws_region" {
  description = "AWS region for the backend and S3 bucket."
  type        = string
  default     = "eu-north-1"
}

variable "instance_type" {
  description = "EC2 instance type for the PrcDrop backend."
  type        = string
  default     = "t3.small"
}

variable "key_name" {
  description = "Existing EC2 key pair name in aws_region."
  type        = string
}

variable "ssh_allowed_cidr" {
  description = "IPv4 CIDR permitted to SSH to the EC2 instance."
  type        = string
}

variable "github_repo_url" {
  description = "Git URL cloned onto the EC2 instance."
  type        = string
}

variable "resend_api_key" {
  description = "Resend API key used by the backend."
  type        = string
  sensitive   = true
}

variable "support_email" {
  description = "Support/sender email configured for the backend."
  type        = string
}

variable "api_base_url" {
  description = "Public API base URL."
  type        = string
  default     = "https://api.prcdrop.me"
}
