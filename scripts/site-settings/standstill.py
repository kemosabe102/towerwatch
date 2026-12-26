# Non-secret settings for the standstill monitor. scripts/pi-update.sh appends
# these to the credentials.py already on the Pi, so its secrets never leave it.
# This repo is public: no keys, passwords or tokens here.
CARRIER = "verizon"
CONNECTION_TYPE = "5g_cellular"  # turns on the M6 signal probe
GATEWAY_IP_OVERRIDE = "10.0.1.1"

# The default speed test moves about 140 MB a run on this link (July 2026).
# 10 MB each way, twice a day, is about 1.2 GB a month. Smaller tests finish
# inside the discarded warm-up on a fast link and read 0 Mbps.
# Upload reads high at this size: part of it is still in the send buffer.
CLOUDFLARE_THROUGHPUT_MAX_TOTAL_BYTES_OVERRIDE = 10_000_000
CLOUDFLARE_UPLOAD_MAX_TOTAL_BYTES_OVERRIDE = 10_000_000
CLOUDFLARE_THROUGHPUT_TESTS_PER_DAY_OVERRIDE = 2
