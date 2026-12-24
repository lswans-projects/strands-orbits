# Confirmed data destination required for every contact

- A Ground Station contact is refused unless its mission profile has a confirmed destination: an S3 recording
  bucket that exists, or a running, SSM-online EC2 receiver. S3 alone is enough.
- The check runs in the local tasker (preflight, review and booking) and in the Greenlight Lambda. `reserve_contact`
  raises, and `check_authorization` returns `authorized=false` with `destination_confirmed=false`.
- The managed demod stack now creates an S3 recording bucket, role and config, and a second dataflow edge to it.
- The Greenlight tool role can read recording configs, list `aws-groundstation-*` buckets and describe SSM instances.
- The managed demod template is uploaded to S3 before deploy, because it exceeds the inline size limit.
