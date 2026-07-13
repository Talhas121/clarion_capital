# iam.tf
# The IAM role Glue assumes, plus the permissions it needs:
#   - S3     : read raw files, write metadata Parquet, use temp/scripts buckets
#   - Secrets: read the DB secret (and the LLM secret if provided)
#   - LLM    : call the LLM service (Amazon Bedrock in the POC)
#   - Logs   : write to CloudWatch Logs
#   - Glue   : the AWS-managed Glue service role policy

data "aws_caller_identity" "current" {}

# Trust policy: allow the Glue service to assume this role.
data "aws_iam_policy_document" "glue_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["glue.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "glue" {
  name               = var.glue_role_name
  assume_role_policy = data.aws_iam_policy_document.glue_assume.json
}

# AWS-managed baseline policy for Glue jobs.
resource "aws_iam_role_policy_attachment" "glue_service" {
  role       = aws_iam_role.glue.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSGlueServiceRole"
}

# S3 access: raw files, scripts, temp, and metadata output.
data "aws_iam_policy_document" "glue_inline" {
  statement {
    sid    = "S3Access"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:ListBucket",
      "s3:DeleteObject"
    ]
    resources = [
      aws_s3_bucket.raw_files.arn,
      "${aws_s3_bucket.raw_files.arn}/*",
      aws_s3_bucket.glue_scripts.arn,
      "${aws_s3_bucket.glue_scripts.arn}/*",
      "arn:aws:s3:::*" # broad for POC temp/metadata paths; tighten for prod
    ]
  }

  statement {
    sid    = "SecretsAccess"
    effect = "Allow"
    # Glue needs to read the DB credentials from Secrets Manager at runtime.
    # local.active_db_secret_arn resolves to:
    #   - var.existing_db_secret_arn        when use_existing_db = true
    #   - the newly created secret's ARN     when use_existing_db = false
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret"
    ]
    resources = compact([local.active_db_secret_arn, var.llm_secret_arn])
  }

  statement {
    sid    = "BedrockAccess"
    effect = "Allow"
    # Permissions to call the Qwen3 235B A22B 2507 model on Bedrock Runtime.
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream"
    ]
    # POC: broad scope so the placeholder region/account still works.
    # TODO: restrict to the specific Qwen model ARN once region/account are final,
    #   e.g. arn:aws:bedrock:${var.llm_region}::foundation-model/${var.llm_model_id}
    #   (foundation-model ARNs have no account id). Tighten before production.
    resources = ["*"]
  }

  statement {
    sid    = "LogsAccess"
    effect = "Allow"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents"
    ]
    resources = ["arn:aws:logs:*:${data.aws_caller_identity.current.account_id}:*"]
  }
}

resource "aws_iam_role_policy" "glue_inline" {
  name   = "${var.glue_role_name}-inline"
  role   = aws_iam_role.glue.id
  policy = data.aws_iam_policy_document.glue_inline.json
}
