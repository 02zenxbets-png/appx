---
name: PW Pro rate limiting
description: Runtime observation about Physics Wallah API throttling during early extraction.
---

The user wants up to 15–20 batch jobs running in parallel, all four content types per chapter fetched together, and page fetches concurrent. The provider rate-limits per token; cap active calls at four per token.

**Why:** Serial content/page calls made extraction too slow, while unbounded page fan-out can overload the API and trigger waits that erase the speed gain.

**How to apply:** Share one four-request semaphore across batch jobs using the same token. Fetch the four chapter content types together and page groups concurrently, preserving page order in output; keep retries token-scoped.
