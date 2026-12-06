#!/bin/sh
# Pre-commit guard: repo ne sme da sadrži privatne IP adrese, kućne putanje ni tokene.
set -e
fail=0
scan() { grep -rnE "$1" --include='*.py' --include='*.java' --include='*.md' --include='*.xml' \
         --include='*.gradle' --include='*.service' . 2>/dev/null | grep -v '^./.git/' || true; }
for pat in '172\.16\.' '/home/paxy' 'paxy\.in\.rs' 'DEFAULT_TOKEN *= *"[^C][^"]*"' \
           'paxypc' 'smart\.paxy' 'bpetarpaxy' 'github_pat_|ghp_'; do
  hits=$(scan "$pat")
  if [ -n "$hits" ]; then echo "NAĐENO ($pat):"; echo "$hits"; fail=1; fi
done
[ "$fail" = 0 ] && echo "OK — nema privatnih podataka"
exit $fail
