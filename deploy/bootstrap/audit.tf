# ── State auditing and tamper alert ──────────────────────────────────────────
# A data-events-only trail records every read/write of the state bucket's
# objects (no management events, so no duplicate-trail charges). An
# EventBridge rule alerts when anyone other than the pipeline roles writes
# or deletes the Lambda stack's state or its lockfile (e.g. a force-unlock or
# a hand edit).

locals {
  trail_name        = "${var.name}-tfstate-audit"
  trail_arn         = "arn:aws:cloudtrail:${var.aws_region}:${local.account_id}:trail/${local.trail_name}"
  audit_bucket      = "${var.state_bucket_name}-audit"
  account_trail_arn = "arn:aws:cloudtrail:${var.aws_region}:${local.account_id}:trail/${var.name}-account"
  audit_trail_arns  = var.enable_account_baseline ? [local.trail_arn, local.account_trail_arn] : [local.trail_arn]
}

resource "aws_s3_bucket" "audit" {
  #checkov:skip=CKV_AWS_18:This bucket holds the CloudTrail logs themselves; logging it would recurse.
  #checkov:skip=CKV_AWS_144:Cross-region replication is out of scope for a single-region project.
  #checkov:skip=CKV2_AWS_62:No consumer for event notifications on audit logs.
  #checkov:skip=CKV_AWS_145:SSE-S3 by decision (no customer-managed KMS key).
  bucket        = local.audit_bucket
  force_destroy = false
}

resource "aws_s3_bucket_versioning" "audit" {
  bucket = aws_s3_bucket.audit.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "audit" {
  bucket                  = aws_s3_bucket.audit.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id

  rule {
    id     = "expire-audit-logs"
    status = "Enabled"
    filter {}

    expiration {
      days = var.audit_log_retention_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.audit]
}

data "aws_iam_policy_document" "audit_bucket" {
  statement {
    sid       = "CloudTrailAclCheck"
    actions   = ["s3:GetBucketAcl"]
    resources = [aws_s3_bucket.audit.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = local.audit_trail_arns
    }
  }

  statement {
    sid       = "CloudTrailWrite"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.audit.arn}/AWSLogs/${local.account_id}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = local.audit_trail_arns
    }
    condition {
      test     = "StringEquals"
      variable = "s3:x-amz-acl"
      values   = ["bucket-owner-full-control"]
    }
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.audit.arn, "${aws_s3_bucket.audit.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "audit" {
  bucket     = aws_s3_bucket.audit.id
  policy     = data.aws_iam_policy_document.audit_bucket.json
  depends_on = [aws_s3_bucket_public_access_block.audit]
}

resource "aws_cloudtrail" "state" {
  #checkov:skip=CKV_AWS_67:Data events for one regional bucket; a multi-region trail would add management-event cost for nothing.
  #checkov:skip=CKV_AWS_252:Alerting is done by the EventBridge rule below, not trail SNS notifications.
  #checkov:skip=CKV_AWS_35:Log files are SSE-S3 encrypted in the audit bucket; no customer-managed KMS key by decision.
  #checkov:skip=CKV2_AWS_10:Logs go to S3 and EventBridge; CloudWatch Logs delivery would duplicate cost.
  name                          = local.trail_name
  s3_bucket_name                = aws_s3_bucket.audit.id
  enable_log_file_validation    = true
  include_global_service_events = false
  is_multi_region_trail         = false

  advanced_event_selector {
    name = "Terraform state object access"

    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }

    field_selector {
      field  = "resources.type"
      equals = ["AWS::S3::Object"]
    }

    field_selector {
      field       = "resources.ARN"
      starts_with = ["${aws_s3_bucket.state.arn}/"]
    }
  }

  depends_on = [aws_s3_bucket_policy.audit]
}

# Not KMS-encrypted: EventBridge cannot publish to a topic encrypted with the
# AWS-managed aws/sns key, and a customer key is out by decision. Alerts carry
# only event metadata (who, which key, when), never state contents.
resource "aws_sns_topic" "state_alerts" {
  #checkov:skip=CKV_AWS_26:See comment above; messages contain no state data.
  name = "${var.name}-tfstate-alerts"
}

data "aws_iam_policy_document" "state_alerts" {
  statement {
    sid       = "EventBridgePublish"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.state_alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.state_tamper.arn]
    }
  }
}

resource "aws_sns_topic_policy" "state_alerts" {
  arn    = aws_sns_topic.state_alerts.arn
  policy = data.aws_iam_policy_document.state_alerts.json
}

resource "aws_sns_topic_subscription" "state_alerts_email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.state_alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_event_rule" "state_tamper" {
  name        = "${var.name}-tfstate-tamper"
  description = "Write/delete of the Lambda stack's Terraform state or lockfile by anyone but the pipeline roles."

  event_pattern = jsonencode({
    source        = ["aws.s3"]
    "detail-type" = ["AWS API Call via CloudTrail"]
    detail = {
      eventSource = ["s3.amazonaws.com"]
      eventName   = ["PutObject", "DeleteObject", "DeleteObjects", "CopyObject"]
      requestParameters = {
        bucketName = [var.state_bucket_name]
        key        = [var.lambda_state_key, "${var.lambda_state_key}.tflock"]
      }
      userIdentity = {
        arn = [{
          "anything-but" = {
            wildcard = [
              "arn:aws:sts::${local.account_id}:assumed-role/${aws_iam_role.deploy.name}/*",
              "arn:aws:sts::${local.account_id}:assumed-role/${aws_iam_role.plan.name}/*",
            ]
          }
        }]
      }
    }
  })
}

resource "aws_cloudwatch_event_target" "state_tamper" {
  rule      = aws_cloudwatch_event_rule.state_tamper.name
  target_id = "sns"
  arn       = aws_sns_topic.state_alerts.arn
}
