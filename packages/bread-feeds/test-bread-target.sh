#!/bin/sh
# Tests the built bread-target: it prefers HTTPS, falls back to HTTP, and keeps
# the configured address when the feeds don't answer.
# usage: test-bread-target.sh PKGDIR
set -eu
selector=$1/opt/bin/bread-target
work=$(mktemp -d)
trap 'status=$?; rm -rf "$work"; exit $status' EXIT
failures=0

check() {
    if grep -qx "$2" "$conf"; then
        echo "PASS: $1"
    else
        echo "FAIL: $1: expected '$2' in:" >&2
        cat "$conf" >&2
        failures=$((failures + 1))
    fi
}

# A fake NLS eReader 3.1.0 root. WGET_HTTPS and WGET_HTTP say which schemes
# its wget can fetch. An Entware-style wget understands every option; a
# busybox-style one fails on -t, and a minimal busybox build on -T as well.
make_root() {
    root=$work/$1
    conf=$root/opt/etc/opkg/bread.conf
    mkdir -p "$root/usr/sbin" "$root/etc" "$root/bin"
    printf '#!/bin/sh\necho _NLSBR20\n' >"$root/usr/sbin/readEeprom"
    echo 'NLS_eReader 3.1.0_build4432' >"$root/etc/sw-versions"
    cat >"$root/bin/wget" <<'EOF'
#!/bin/sh
if [ "${1:-}" = --help ]; then
    case "$WGET_STYLE" in
        entware) printf '%s\n' '  -T,  --timeout=SECONDS' '  -t,  --tries=NUMBER' ;;
        busybox) printf '\t-T SEC\t\tNetwork read timeout\n' ;;
    esac
    exit 0
fi
echo "$*" >>"$WGET_LOG"
for arg; do
    case "$WGET_STYLE/$arg" in busybox/-t|minimal/-t|minimal/-T) exit 1 ;; esac
    url=$arg
done
case "$url" in
    https://*) [ "$WGET_HTTPS" = 1 ] ;;
    http://*) [ "$WGET_HTTP" = 1 ] ;;
    *) exit 1 ;;
esac
EOF
    chmod 755 "$root/usr/sbin/readEeprom" "$root/bin/wget"
    if [ "$2" = entware ]; then
        mkdir -p "$root/opt/bin"
        mv "$root/bin/wget" "$root/opt/bin/wget"
    fi
}

run() {
    # $1 $2: whether HTTPS and HTTP work; the rest: bread-target's arguments.
    https=$1 http=$2
    shift 2
    BREAD_ROOT=$root WGET_HTTPS=$https WGET_HTTP=$http WGET_STYLE=$style \
        WGET_LOG=$root/wget.log PATH="$root/bin:$PATH" \
        sh "$selector" "$@" >/dev/null 2>&1
}

style=entware
make_root entware entware
run 1 1 update
check 'Entware wget with TLS uses HTTPS' 'src/gz bread-all https://openbread.bussiere.dev/all'
run 0 1 update
check 'falls back to HTTP when HTTPS fails' 'src/gz bread-all http://openbread.bussiere.dev/all'
run 1 1 update
check 'returns to HTTPS once it works' 'src/gz bread-all https://openbread.bussiere.dev/all'
run 0 1 update http://mirror.example/feeds
check 'tries HTTPS on a mirror given as HTTP' 'src/gz bread-all http://mirror.example/feeds/all'
run 0 0 update
check 'keeps the configured address offline' 'src/gz bread-all http://mirror.example/feeds/all'
check 'still selects the unit target offline' 'src/gz bread-nls-ereader-3.1.0 http://mirror.example/feeds/nls-ereader-3.1.0'
run 1 1 update file:///opt/local-feed
check 'leaves other schemes alone' 'src/gz bread-all file:///opt/local-feed/all'

style=busybox
make_root busybox busybox
run 0 0 update
check 'no configuration and offline defaults to HTTPS' 'src/gz bread-all https://openbread.bussiere.dev/all'
run 0 1 update
check 'firmware wget without TLS uses HTTP' 'src/gz bread-all http://openbread.bussiere.dev/all'
if grep -q -- '-t ' "$root/wget.log"; then
    echo 'FAIL: passed -t to a wget that lacks --tries' >&2
    failures=$((failures + 1))
fi

style=minimal
make_root minimal busybox
run 0 1 update
check 'busybox wget without -T still falls back to HTTP' 'src/gz bread-all http://openbread.bussiere.dev/all'

[ "$failures" = 0 ] || { echo "$failures failed" >&2; exit 1; }
