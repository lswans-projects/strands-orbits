# Aurora branch verification

The agent does not touch AWS. Run these commands yourself on a disposable Aurora PostgreSQL branch that contains fake data only. The test creates roles, schemas, tables, and views.

Set `BRANCH_CLUSTER`, `PGUSER`, and `PGPASSWORD` in your shell first. Set the branch's Serverless v2 auto-pause to 24 hours:

```bash
aws rds modify-db-cluster \
  --db-cluster-identifier "${BRANCH_CLUSTER}" \
  --serverless-v2-scaling-configuration 'MinCapacity=0,MaxCapacity=1,SecondsUntilAutoPause=86400' \
  --apply-immediately
```

Wait for the branch to become available, then set `BRANCH_ENDPOINT` and run the same database tests used locally:

```bash
export ORBITS_TEST_POSTGRES_DSN="host=${BRANCH_ENDPOINT} port=5432 dbname=postgres user=${PGUSER} password=${PGPASSWORD} sslmode=require"
cd /local/home/luswanso/.kiro/crew/workspace/strands-orbits
hatch run test tests/test_schema_skill.py
```

The DSN must belong to a DBA role that can create roles, schemas, tables, and views. Do not use real ITAR data. Delete the disposable branch when finished.

Local PostgreSQL tests are useful checks of SQL and role behavior. They are not proof that an Aurora branch, Aurora masking, or Aurora network controls work.
