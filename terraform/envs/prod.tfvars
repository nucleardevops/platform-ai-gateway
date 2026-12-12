environment              = "prod"
vpc_id                   = "vpc-REPLACE_ME"
database_subnet_ids      = ["subnet-REPLACE_ME_A", "subnet-REPLACE_ME_B"]
db_instance_class        = "db.t4g.medium"
db_multi_az              = true
db_deletion_protection   = true
docs_sync_principal_arns = []
