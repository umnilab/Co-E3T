# Modeled Birmingham charging scenario

These six unchanged files come from the repository's supplied
`data/Birmingham/facility/charging_station/birmingham_cs` scenario. The manifest
records SHA-256 checksums and byte sizes for each file.

The scenario contains **1,224 locations**, each with one Level 2 port, one DC fast
charging port, and one bus port. The shapefile attributes identify bus stops;
these ports are **modeled infrastructure, not a verified real charging
inventory**. The geometry uses WGS 84 longitude/latitude, matching the geographic
facility-input convention of the Birmingham simulator bundle.

The weekly baseline uses finite simulator batteries and automatic native
charging with this supplied infrastructure assumption. Template charging powers
are 10 kW for Level 2 and 100 kW for DC fast and bus ports. Those powers and the
fleet's battery, charging-threshold, and queue behavior are model settings, not
calibrated observations. Charging availability can change service outcomes.

`prepare_bundled_charging` verifies and copies these sidecars to the managed
`data/Birmingham/facility/charging_station/birmingham_transit_baseline_cs` prefix
for the normal simulator data mount. A custom charging prefix is left untouched.
The original `birmingham_cs` asset is preserved.
