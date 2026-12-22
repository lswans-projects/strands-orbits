### Added

- Live tasking now retries transient CelesTrak orbit-feed failures three times
  with backoff. The terminal prints each retry. A final failure gives a clear
  error instead of a traceback. Policy and feed-validation failures are not
  retried.
