# networking.tf
# Networking is only needed when Terraform creates a NEW Aurora cluster, and for
# a Glue connection that reaches a database inside a VPC.
#
# For the POC we keep this minimal:
#   - A DB subnet group (only when creating a new DB).
#   - A Glue connection so the Glue job can reach a VPC-private database.
#
# If your database is publicly reachable or you are only testing extraction,
# you can leave these unused.

# Subnet group for a newly created Aurora cluster.
resource "aws_db_subnet_group" "this" {
  count      = var.use_existing_db ? 0 : 1
  name       = "${var.project_name}-db-subnets"
  subnet_ids = var.db_subnet_ids
}

# Glue network connection so the job can reach a private Aurora endpoint.
# Only created when we have subnet + security group details to use.
resource "aws_glue_connection" "aurora" {
  count = length(var.private_subnet_ids) > 0 && length(var.security_group_ids) > 0 ? 1 : 0

  name            = "${var.project_name}-aurora-connection"
  connection_type = "NETWORK"

  physical_connection_requirements {
    availability_zone      = null
    subnet_id              = var.private_subnet_ids[0]
    security_group_id_list = var.security_group_ids
  }
}
