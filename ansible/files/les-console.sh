#!/bin/sh
# Root-owned forced command: never evaluate browser or SSH input as shell code.
PATH=/usr/bin:/bin
export PATH
case "$SSH_ORIGINAL_COMMAND" in
  '/usr/bin/hostname') exec /usr/bin/hostname ;;
  '/usr/bin/whoami') exec /usr/bin/whoami ;;
  '/usr/bin/uptime') exec /usr/bin/uptime ;;
  '/usr/bin/df -h -l') exec /usr/bin/df -h -l ;;
  '/usr/bin/free -m') exec /usr/bin/free -m ;;
  '/usr/bin/systemctl show les-agent --property=ActiveState,SubState,MainPID --no-pager')
    exec /usr/bin/systemctl show les-agent --property=ActiveState,SubState,MainPID --no-pager ;;
  *) printf '%s\n' 'Command denied by LES terminal policy' >&2; exit 126 ;;
esac
