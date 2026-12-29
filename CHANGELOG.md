## Changelog
### 0.3.5 (2026-12-29)
* (simatec) Integration is now available in the Home Assistant Marketplace (HACS default)
* (simatec) Update installation instructions
* (simatec) Add PayPal and GitHub Sponsors links

### 0.3.4 (2026-12-29)
* (simatec) Mask API key in setup and reconfigure dialogs
* (simatec) Update sensor documentation

### 0.3.3 (2026-12-26)
* (simatec) Add HACS and hassfest validation
* (simatec) Fix size of icon and logo
* (simatec) Add integration category

### 0.3.2 (2026-12-25)
* (simatec) Fix daily consumption being reset to 0 on restart or reload (#14)
* (simatec) Fix daily reset to happen at local midnight instead of UTC (#14)
* (simatec) Fix daily consumption always being 0 at long polling intervals
* (simatec) Fix flow rate dropping to 0 when no new reading is available
* (simatec) Fix negative values after a meter replacement
* (simatec) Change state class of daily consumption to total with last_reset

### 0.3.1 (2026-11-17)
* (simatec) Fix device class of flow rate sensor for the energy dashboard (volume_flow_rate)

### 0.3.0 (2026-11-16)
* (simatec) Configurable polling interval (default 10 min, minimum 5 min)
* (simatec) Settings can be changed after setup (options and reconfigure flow)

### 0.2.0 (2026-04-12)
* (simatec) History data added

### 0.1.1 (2026-04-10)
* (simatec) Fix request

### 0.1.0 (2026-04-06)
* (simatec) first official version