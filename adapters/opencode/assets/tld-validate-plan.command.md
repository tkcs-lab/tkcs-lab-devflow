---
description: Validate a tld plan manifest without changing anything
---
The argument is exactly one plan path: `$ARGUMENTS`

The path may contain only letters, digits, dot, underscore, slash and hyphen: no spaces, no quotes, no other shell characters, and it must not start with `-`. If the argument is empty, has more than one word or contains any other character, stop, run nothing and say why.

Otherwise run `~/.local/bin/tld plan validate-manifest --profile .tld/toolkit.yaml -- '<that path>'` with the shell tool in the project directory, with the path in single quotes after `--`, and report its output verbatim. Change no file.
