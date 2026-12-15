output "api_url" {
  description = "HTTPS URL for the PrcDrop API."
  value       = "https://api.prcdrop.me"
}

output "ec2_public_ip" {
  description = "Elastic IP address assigned to the backend."
  value       = aws_eip.backend.public_ip
}

output "s3_bucket_name" {
  description = "Private S3 bucket hosting the frontend."
  value       = aws_s3_bucket.frontend.bucket
}

output "cloudfront_distribution_id" {
  description = "CloudFront distribution ID for the frontend."
  value       = aws_cloudfront_distribution.frontend.id
}
