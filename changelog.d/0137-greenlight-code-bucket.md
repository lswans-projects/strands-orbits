### Added

- `strands-orbits greenlight create-bucket --bucket NAME` creates the Lambda
  code bucket with public access blocked, SSE-S3 encryption, versioning and
  bucket-owner-enforced ownership. It reuses a bucket the profile already owns
  and prints the upload command. The setup guide now uses it before the S3
  upload step.
