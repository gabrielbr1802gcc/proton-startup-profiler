# Changelog

This project follows semantic versioning.

## 0.2.0 - 2026-12-26

- Resolve library, game and prefix filesystems and distinct backing disks. Measure per-device IOPS, throughput, latency, request size, queue depth and busy time.
- Record process and thread logical and storage I/O. Aggregate live thread deltas once, and retain blocked workers and per-disk wait overlap.
- Separate automatic GTFO initialization, manual interactivity and final sample time. Capture three additional seconds by default.
- Report coverage, precision limits, collector CPU, memory and I/O costs. Accept decimal GPU sensor readings.
- Compare standalone reports and reanalyze local captures from 0.1.0.

## 0.1.0 - 2026-12-26

- Added local Steam discovery, App ID tracking and startup milestones.
- Added Linux task counters, pressure, storage, NVIDIA and selective log probes.
- Added GTFO event categories, private run comparison, offline HTML and JSON reports and optional single-user ACL export.
- Added synthetic Linux tests and GitHub Actions.
