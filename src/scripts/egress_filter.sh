set -eu -o pipefail

TABLE_FAMILY="inet"
TABLE="alka_egress"

BLOCK_V4="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4"
BLOCK_V6="::/128 ::1/128 100::/64 fc00::/7 fe80::/10 ff00::/8 2002::/16 2001::/23 2001:10::/28 2001:db8::/32 64:ff9b:1::/48 3fff::/20 ::ffff:0:0/96"
ALLOW_PAIRS="172.20.0.0/16/5432 172.20.0.0/16/6379 172.20.0.0/16/8080"
GATEWAY="172.20.0.1"

[ "${EGRESS_FILTER_ENABLED:-true}" = "true" ] \
    || { echo "egress_filter: disabled via EGRESS_FILTER_ENABLED"; exit 0; }
[ "${EGRESS_FILTER_SIMULATE_FAILURE:-false}" = "true" ] \
    && { echo "egress_filter: SIMULATED FAILURE (fail-fast verification knob)" >&2; exit 1; }
command -v nft >/dev/null 2>&1 \
    || { echo "egress_filter: nft binary missing in image" >&2; exit 1; }

nft delete table "${TABLE_FAMILY}" "${TABLE}" 2>/dev/null || true
nft add table "${TABLE_FAMILY}" "${TABLE}"
nft add chain "${TABLE_FAMILY}" "${TABLE}" \
    "output { type filter hook output priority 0; policy accept; }"

csv() { echo "$*" | tr ' ' ','; }

nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ct state established,related counter accept"

grep -Eq '^[[:space:]]*nameserver[[:space:]]+127\.0\.0\.11([[:space:]]|$)' /etc/resolv.conf \
    || { echo "egress_filter: Docker DNS stub 127.0.0.11 missing from /etc/resolv.conf" >&2; exit 1; }
nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ct original ip daddr 127.0.0.11 oifname lo meta l4proto udp ct original proto-dst 53 counter accept"
nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ct original ip daddr 127.0.0.11 oifname lo meta l4proto tcp ct original proto-dst 53 counter accept"

PAIR_PORTS=""
for pair in ${ALLOW_PAIRS}; do
    PAIR_PORTS="${PAIR_PORTS:+${PAIR_PORTS}, }${pair##*/}"
done
nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ip daddr ${GATEWAY} tcp dport { ${PAIR_PORTS} } counter reject with icmpx type host-unreachable"

for pair in ${ALLOW_PAIRS}; do
    subnet="${pair%/*}"
    port="${pair##*/}"
    nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
        "ip daddr ${subnet} tcp dport ${port} counter accept"
done

nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "oifname lo counter reject with icmpx type host-unreachable"

nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ip daddr { $(csv ${BLOCK_V4}) } counter reject with icmpx type host-unreachable"
nft add rule "${TABLE_FAMILY}" "${TABLE}" output \
    "ip6 daddr { $(csv ${BLOCK_V6}) } counter reject with icmpx type host-unreachable"

echo "egress_filter: ruleset loaded (allow ${ALLOW_PAIRS}; gateway ${GATEWAY} rejected on ${PAIR_PORTS})"
