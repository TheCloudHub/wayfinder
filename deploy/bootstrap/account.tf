# ── Account security baseline ────────────────────────────────────────────────
# Zero-cost account-wide controls. They belong to the account, not the app:
# if this account ever hosts more workloads, or joins an AWS Organization with
# an organization trail and analyzer, move them out or set
# enable_account_baseline = false.

# Management events in every Region, kept in the audit bucket for
# audit_log_retention_days (CloudTrail Event history only keeps 90 days). The
# first copy of management events is free; only S3 storage is billed (cents).
resource "aws_cloudtrail" "account" {
  #checkov:skip=CKV_AWS_35:Log files are SSE-S3 encrypted in the audit bucket; no customer-managed KMS key by decision.
  #checkov:skip=CKV_AWS_252:No SNS notification per log file; alerting is EventBridge-based.
  #checkov:skip=CKV2_AWS_10:Logs go to S3; CloudWatch Logs delivery would add cost.
  count = var.enable_account_baseline ? 1 : 0

  name                          = "${var.name}-account"
  s3_bucket_name                = aws_s3_bucket.audit.id
  is_multi_region_trail         = true
  include_global_service_events = true
  enable_log_file_validation    = true

  event_selector {
    read_write_type           = "All"
    include_management_events = true
  }

  depends_on = [aws_s3_bucket_policy.audit]
}

# Flags any resource policy that grants access outside this account (S3,
# IAM role trusts, KMS, Lambda, SQS, ...). The external-access analyzer is free.
resource "aws_accessanalyzer_analyzer" "account" {
  count = var.enable_account_baseline ? 1 : 0

  analyzer_name = "${var.name}-account"
  type          = "ACCOUNT"
}
