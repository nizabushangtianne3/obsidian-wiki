---
title: 429 storm during gateway cutover
summary: During the nginx to envoy cutover the edge answered 429 for every internal load test request because the new envoy routes declared a 20 rps per-route limit where nginx had none.
source: bench-fixture
---
# 429 storm during gateway cutover

Raw capture of the 2026-04-02 nginx to envoy cutover. For about six hours the
edge returned 429 for every request from the internal load test client because
the new envoy routes declared a per-route limit of 20 rps while the old nginx
config had no per-route limit at all. Internal test traffic is bursty at roughly
45 rps for ten seconds at a time, so every burst tripped the limiter.

Mitigation applied during the incident: raise the internal route limit to 60
rps, keep the public routes at 20 rps, and make the load test spread bursts
across 60 seconds. The raw rate limit service counters for that window are
quoted below for replay purposes.
