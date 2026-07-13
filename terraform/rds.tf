# rds.tf
# Aurora PostgreSQL cluster.
#
# IMPORTANT SAFETY RULE:
#   - When use_existing_db = true, NOTHING here is created. We never touch,
#     modify, or drop the existing database. We only reference its details
#     (host/port/name/secret) through variables.
#   - When use_existing_db = false (and create_new_db = true), Terraform creates
#     a small new Aurora PostgreSQL cluster for the POC.
#
# We never run destructive operations. deletion_protection is left at the AWS
# default and skip_final_snapshot is set only because this is a throwaway POC DB.

locals {
  # Create a new DB only when both flags agree.
  make_new_db = (!var.use_existing_db && var.create_new_db) ? 1 : 0
}

resource "aws_rds_cluster" "this" {
  count = local.make_new_db

  cluster_identifier   = var.db_cluster_identifier
  engine               = "aurora-postgresql"
  engine_mode          = "provisioned"
  database_name        = var.db_name
  master_username      = var.db_username
  master_password      = random_password.db[0].result
  db_subnet_group_name = try(aws_db_subnet_group.this[0].name, null)
  vpc_security_group_ids = var.security_group_ids

  # POC-friendly settings. Review before any real use.
  skip_final_snapshot = true
  storage_encrypted   = true
}

resource "aws_rds_cluster_instance" "writer" {
  count = local.make_new_db

  identifier         = "${var.db_cluster_identifier}-writer"
  cluster_identifier = aws_rds_cluster.this[0].id
  instance_class     = var.db_instance_class
  engine             = aws_rds_cluster.this[0].engine
}

# A single place the rest of the config reads the active DB connection details,
# regardless of whether the DB is existing or newly created.
locals {
  active_db_host = var.use_existing_db ? var.existing_db_host : try(aws_rds_cluster.this[0].endpoint, "")
  active_db_port = var.use_existing_db ? var.existing_db_port : 5432
  active_db_name = var.use_existing_db ? var.existing_db_name : var.db_name
}
