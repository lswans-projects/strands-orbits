# Aurora production-profile template

- Added `templates/aurora-serverless-prod.yaml`: Serverless v2 with `MinCapacity` 0.5 and no auto-pause, a `MaxCapacity` parameter (default 4), writer and reader in different Availability Zones, 35-day backups, `Snapshot` deletion and replace policies on the cluster, a retained customer KMS key, a 2557-day encrypted log group for `postgresql` exports, pgaudit in the cluster parameter group, and a `DataClassification` parameter that only accepts `fake-only`.
- After deploy, pgaudit still needs `CREATE EXTENSION pgaudit;` run once in the database; CloudFormation cannot do this.
- The dev template's managed master secret now uses the customer KMS key (`MasterUserSecret.KmsKeyId`).
- Added `tests/test_template_aurora_prod.py`, including a dev/prod shared-property drift test and an engine version/family allowlist. No AWS deployment is performed.
