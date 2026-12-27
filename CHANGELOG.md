# Changelog

Versions follow [semantic versioning](https://semver.org). Before 1.0, minor versions may change
how things work.

## 0.3.0

### Changed
- Times come from the amount of each kind of work in a plan instead of its total cost. In our
  benchmark, false alarms fell from 10 to 3 of 306 forecasts. The typical error after adding an
  index fell from 4.1x to 1.3x.
- Checks are about 4 times faster, because only the days that matter are loaded.
- The forecast range is set to hold 9 in 10 real times.

### Added
- Columns that hold another table's ids are recognised without a foreign key.
- `benchmarks/techniques.py` compares twelve ways of forecasting time.
- Architecture, workflow and tech stack in the README.

## 0.2.0

### Added
- Live demo: a six-step tour of why apps get slow, and a page to try your own numbers.
- Azure Container Apps template and automatic deployment.
- `slowguard --version`.
- Project roles, code of conduct and release process.

### Changed
- Times of one second or more are shown in seconds in the web report.

### Fixed
- Forecasts from an older snapshot. PostgreSQL compares dates with today, so a snapshot saved weeks
  ago looked like an app with no recent rows. One forecast was wrong by 213 days.

## 0.1.0

First version: `slowguard snapshot`, `slowguard check`, the GitHub Action and the accuracy
benchmarks. It was not published as a release.
