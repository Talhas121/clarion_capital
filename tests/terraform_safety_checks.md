# Terraform safety checks (non-destructive)

These commands validate the Terraform code **without creating anything**.
They never run `terraform apply` and never touch real AWS resources.

> Terraform was not installed on the machine where the test suite was run, so
> these were not executed automatically. Run them yourself once Terraform is
> installed: https://developer.hashicorp.com/terraform/downloads

## Windows PowerShell

```powershell
cd terraform

# 1. Check formatting (no files are changed; -check just reports).
terraform fmt -check

# 2. Initialize WITHOUT configuring any backend or creating resources.
terraform init -backend=false

# 3. Validate the configuration is internally consistent.
terraform validate
```

## What each command does

| Command | Purpose | Safe? |
|---------|---------|-------|
| `terraform fmt -check` | Reports files that are not canonically formatted | Yes (read-only) |
| `terraform init -backend=false` | Downloads providers, skips backend/state setup | Yes (no resources) |
| `terraform validate` | Checks syntax and internal references | Yes (no resources) |

## Do NOT run (destructive / creates resources)

```
terraform apply      # creates/changes real infrastructure
terraform destroy    # deletes real infrastructure
```

If `terraform fmt -check` reports files, fix them with `terraform fmt` (no
`-check`), which rewrites the files to canonical formatting. This only changes
whitespace/alignment, never logic.
