# Changelog

All notable changes to the iHealth Bluetooth Home Assistant integration will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0]

### Added

- First version: local Bluetooth support for current-generation iHealth devices, with no cloud account:
  - KN-550BT (iHealth Track) blood pressure monitor, tested on real hardware (firmware 3.0.8).
  - KD-723 blood pressure monitor, BG5S, BG1A and BG1S glucose meters, HS2S and HS2S Pro scales, PT3SBT thermometer and PO1 pulse oximeter. These are implemented from iHealth's SDK and not yet tested on hardware.
- Bluetooth discovery. Older hardware generations with iHealth's earlier protocol are recognised and turned away.
- Syncs whenever a device wakes up. Readings taken while out of range arrive at the next wake-up, and live results are caught on devices without memory.
- Sensors per measurement type, plus last measurement, stored readings, battery and last sync.
- `ihealth_ble_<kind>` events for every new reading.
- Device memory is never erased, and no settings, calibration or firmware commands are ever sent.
- Tested against Home Assistant 2026.11.1.
