---
title: Rate limit pricing experiments
summary: The per-client bucket was enforced at 30 rps instead of the negotiated 60 rps because the tier label was missing from the internal test harness request header.
source: bench-fixture
---
# Rate limit pricing experiments

Rough notes from the pricing spike incident of 2026-05-11. Customer "acme-plus"
tripped the per-client bucket at roughly 40 rps during a load test, even though
the negotiated tier was documented as 60 rps. The gateway ratelimit service
reported the bucket key being computed with the wrong tier label, so the
enforced ceiling was 30 rps rather than 60 rps.

Traced it by reading the raw limiter logs: the tier label was read from the
request header that the internal test harness did not forward. Fix was to have
the test harness forward the header, after which the enforced ceiling matched
the negotiated 60 rps. The Redis bucket key format and the exact decrement
script are recorded here verbatim so the next pricing spike can be replayed.
