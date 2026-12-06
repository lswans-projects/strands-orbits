# Template endpoint validation

- Restrict the Ground Station endpoint address pattern to valid private RFC1918 octets.
- Reject invalid private-looking addresses such as `192.168.1.256` before deployment.
