#!/bin/sh
# Tests the built bread-target: it uses HTTPS only, upgrades http:// addresses,
# refuses a unit that can reach the feeds only over HTTP, and keeps the HTTPS
# address when the feeds don't answer.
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

# The config must not hold a line that uses plain HTTP.
check_no_http() {
    if grep -q 'http://' "$conf"; then
        echo "FAIL: $1: the config uses HTTP:" >&2
        cat "$conf" >&2
        failures=$((failures + 1))
    else
        echo "PASS: $1"
    fi
}

# bread-target must exit nonzero, say $2, and leave the config as it was.
refuses() {
    before=$(cat "$conf" 2>/dev/null || echo none)
    shift_name=$1 expected=$2
    shift 2
    if run "$@"; then
        echo "FAIL: $shift_name: bread-target succeeded" >&2
        failures=$((failures + 1))
    elif ! grep -q -- "$expected" "$root/out.log"; then
        echo "FAIL: $shift_name: expected '$expected' in:" >&2
        cat "$root/out.log" >&2
        failures=$((failures + 1))
    elif [ "$before" != "$(cat "$conf" 2>/dev/null || echo none)" ]; then
        echo "FAIL: $shift_name: the config changed" >&2
        failures=$((failures + 1))
    else
        echo "PASS: $shift_name"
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

allow=
run() {
    # $1 $2: whether HTTPS and HTTP work; the rest: bread-target's arguments.
    https=$1 http=$2
    shift 2
    BREAD_ROOT=$root WGET_HTTPS=$https WGET_HTTP=$http WGET_STYLE=$style \
        WGET_LOG=$root/wget.log BREAD_ALLOW_HTTP=$allow PATH="$root/bin:$PATH" \
        sh "$selector" "$@" >"$root/out.log" 2>&1
}

style=entware
make_root entware entware
run 1 1 update
check 'Entware wget with TLS uses HTTPS' 'src/gz bread-all https://openbread.bussiere.dev/all'
check_no_http 'the default config has no HTTP'
refuses 'does not fall back to HTTP when HTTPS fails' 'plain HTTP is not used' 0 1 update
check 'keeps the HTTPS feeds after a refusal' 'src/gz bread-all https://openbread.bussiere.dev/all'
refuses 'names the packages that give a unit TLS' 'wget-ssl' 0 1 update
run 1 1 update http://mirror.example/feeds
check 'upgrades a mirror given as HTTP' 'src/gz bread-all https://mirror.example/feeds/all'
refuses 'refuses an HTTP mirror that has no HTTPS' 'plain HTTP is not used' 0 1 update http://other.example/feeds
run 0 0 update
check 'keeps the HTTPS address offline' 'src/gz bread-all https://mirror.example/feeds/all'
check 'still selects the unit target offline' 'src/gz bread-nls-ereader-3.1.0 https://mirror.example/feeds/nls-ereader-3.1.0'
printf 'src/gz bread-all http://old.example/feeds/all\n' >"$conf"
run 0 0 update
check 'an old HTTP config becomes HTTPS offline' 'src/gz bread-all https://old.example/feeds/all'
check_no_http 'nothing is left on HTTP after the upgrade'
printf 'src/gz bread-all http://old.example/feeds/all\n' >"$conf"
run 0 0 reset
check 'reset upgrades an old HTTP address' 'src/gz bread-all https://old.example/feeds/all'
run 1 1 update file:///opt/local-feed
check 'leaves other schemes alone' 'src/gz bread-all file:///opt/local-feed/all'
allow=1
run 0 1 update http://lan-mirror.example/feeds
check 'BREAD_ALLOW_HTTP=1 keeps an HTTP mirror' 'src/gz bread-all http://lan-mirror.example/feeds/all'
run 0 0 reset
check 'BREAD_ALLOW_HTTP=1 keeps it through reset' 'src/gz bread-all http://lan-mirror.example/feeds/all'
allow=

style=busybox
make_root busybox busybox
run 0 0 update
check 'no configuration and offline defaults to HTTPS' 'src/gz bread-all https://openbread.bussiere.dev/all'
rm -f "$conf"
refuses 'firmware wget without TLS is refused, not sent to HTTP' 'wget-ssl' 0 1 update
if [ -e "$conf" ]; then
    echo 'FAIL: wrote feeds for a unit that cannot use HTTPS' >&2
    failures=$((failures + 1))
fi
if grep -q -- '-t ' "$root/wget.log"; then
    echo 'FAIL: passed -t to a wget that lacks --tries' >&2
    failures=$((failures + 1))
fi

style=minimal
make_root minimal busybox
refuses 'busybox wget without -T is refused too' 'wget-ssl' 0 1 update

[ "$failures" = 0 ] || { echo "$failures failed" >&2; exit 1; }
