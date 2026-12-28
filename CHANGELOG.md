# Changelog

All notable changes to the iHealth Bluetooth Home Assistant integration will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.1]

### Changed

- The README's install instructions start with the Home Assistant Marketplace, followed by HACS and manual installation.

### Fixed

- KD-723: the clock is no longer set if the monitor's reply is too short to include its 12/24-hour display setting. Before, such a reply could have switched the display to 24-hour.

## [1.1.0]

### Changed

- The KD-723 is now tested on real hardware (firmware 1.1.8), including setting its clock.
- Devices not yet tested on real hardware are read-only. They no longer get their clock set (BG5S, BG1A, PT3SBT, HS2S, HS2S Pro) or a measurement armed (BG5S, BG1S). As a result, the BG5S no longer catches a result live, and the BG1S may not report results at all. The README lists every write the integration sends and the hardware it was checked on.
- The HS2S and HS2S Pro read their battery with the battery command, and take the hardware revision from Device Information, as iHealth's SDK does.

### Security

- Diagnostics no longer include reading values, device-specific details or the entry title, which carried part of the Bluetooth address. They keep the model, versions, counts and times.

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
