### Fixed

- The terminal approver now opens `/dev/tty` separately for reading and writing.
  Some terminals reject `r+` as non-seekable, which silently denied every
  reservation before showing the approval code. A regression test covers that
  terminal behavior.
