# iHealth Bluetooth integration for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/integration)

`ihealth_ble` is a _custom component_ for [Home Assistant](https://www.home-assistant.io/). It reads blood pressure, blood glucose, weight and body composition, body temperature and blood oxygen from **iHealth** health devices over Bluetooth, locally, with no iHealth account or cloud.

## Supported devices

| Device | Type | Status |
|---|---|---|
| **KN-550BT** (iHealth Track) | Blood pressure monitor | **Tested** on real hardware (firmware 3.0.8) |
| **KD-723** (current hardware) | Blood pressure monitor | **Tested** on real hardware (firmware 1.1.8) |
| BG5S (current hardware) | Blood glucose meter | Untested |
| BG1A | Blood glucose meter | Untested |
| BG1S | Blood glucose meter | Untested, live readings only, may not report anything (see below) |
| HS2S, HS2S Pro | Body-composition scales | Untested |
| PT3SBT | Forehead thermometer | Untested |
| PO1 | Fingertip pulse oximeter | Untested, live readings only (see below) |

Every device was implemented from iHealth's own Android SDK. They all share the same Bluetooth transport and handshake, and that shared layer is proven on the KN-550BT and the KD-723. What hasn't been tried on real hardware is each untested device's own commands and data formats. **Untested devices are only read, never written to** (see [What it writes to your devices](#what-it-writes-to-your-devices)). If you own one of them, please try it and [open an issue](https://github.com/mutilator/homeassistant-ihealth-ble/issues) with what you see, good or bad. Turn on debug logging first (see Troubleshooting). Diagnostics also say whether a device is tested.

Older hardware generations that use iHealth's earlier Bluetooth protocol (for example older KN-550BT, KD-723 and BG5S units) are recognised during setup and turned away. Models that use Bluetooth Classic (BP5, BP7) can't work with Home Assistant at all.

## Requirements

- Home Assistant 2025.8 or newer (tested with 2026.11.1).
- A Bluetooth adapter that can make **connections** and is within range of the device. Either works:
  - an adapter on the Home Assistant host, or
  - an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) with `active: true`.

## Installation

### Home Assistant Marketplace (recommended)

The Marketplace is built into Home Assistant 2026.11 and newer.

[![Open this repository on your Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=mutilator&repository=homeassistant-ihealth-ble&category=integration)

1. Use the button above (it says HACS, but opens the Marketplace), or go to **Settings → Marketplace** and search for **iHealth Bluetooth**.
2. Open it and select **Install**, then **Install** again to confirm.
3. Restart Home Assistant. It only starts discovering iHealth devices automatically after a restart.
4. [Add your device](#add-your-device).

### HACS (Home Assistant 2025.8 to 2026.10)

1. Use the button above, or open **HACS** and search for **iHealth Bluetooth**. You don't need to add a custom repository.
2. Select **Download**.
3. Restart Home Assistant.
4. [Add your device](#add-your-device).

### Manual

1. Copy `custom_components/ihealth_ble` into your `config/custom_components/` folder.
2. Restart Home Assistant.
3. [Add your device](#add-your-device).

### Add your device

**Wake the device** by using it or pressing its button. It is then discovered automatically: go to **Settings → Devices & services** and confirm it. You can also add it by hand with **Add integration → iHealth Bluetooth** while it is awake.

## How it works

iHealth devices sleep almost all of the time and can't be reached then. When you use one, it wakes up and advertises over Bluetooth for a short while. Home Assistant connects as soon as it sees the device, and again at most every 30 seconds while it stays awake. Each time it authenticates with the device's handshake, then:

- **Devices with a memory** (KN-550BT, KD-723, BG5S, BG1A, HS2S, HS2S Pro, PT3SBT) download every stored reading, so readings taken while Home Assistant was out of reach arrive at the next wake-up.
- **Clocks:** the KN-550BT and KD-723 get their clock set, as the iHealth app does. The KD-723 only gets it set if it is more than 2 minutes off, and its 12/24-hour display setting is sent back unchanged. Untested devices keep whatever time the iHealth app last set. If it was never set, their readings may carry the wrong time, and devices that flag this show it as `time_uncertain`.
- **The BG1S glucose meter and the PO1 oximeter have no memory.** Home Assistant stays connected and catches the result live:
  - **BG1S:** it only reports to a device that connected *before* blood was applied. Insert the strip, wait until Home Assistant has connected, then apply blood. The iHealth app also sends a measurement-mode command first. This integration doesn't send it until someone confirms it on real hardware, so the BG1S may not report a result at all.
  - **PO1:** Home Assistant records the median once SpO2 and pulse have settled.
- **The BG1A glucose meter and the thermometer** also catch a result taken while Home Assistant is connected.

Polling stops while the device sleeps, so nothing drains its batteries. On the KN-550BT this was measured: Home Assistant's connections don't keep it awake.

**Nothing is ever erased.** Devices keep their readings after a sync, so the iHealth app still gets everything. The integration never sends any delete, reset, settings, calibration or firmware-update command. The tests check this for every device.

## What it writes to your devices

Reading a device takes the authentication handshake, read requests, and acknowledgements of messages the device pushes. iHealth's SDK sends these too, and in the SDK none of them changes a setting or stored data. Beyond that, the integration only sends writes that were checked on real hardware:

| Device | Write | When | Checked on | Observed effect |
|---|---|---|---|---|
| KN-550BT | Set the clock (command `0x21`, sent with the function-info query) | Every sync | Firmware 3.0.8 | The clock had been running 20 minutes fast and was correct after the sync. |
| KD-723 | Set the clock (command `0x23`), with the 12/24-hour display flag the monitor reported | Only when the clock is more than 2 minutes off | Firmware 1.1.8, hardware 1.1.0 | A clock that had drifted was corrected. |

**Every other device is read-only.** iHealth's SDK also sets the clock on the BG5S (`0x49`), BG1A (`0xA4`), PT3SBT (`0x01`), HS2S and HS2S Pro (`0x10`), and arms a measurement on the BG5S (`0x31`) and BG1S (`0xA1`). The integration sends none of these until someone has checked them on that device. The tests fail if an untested device sends any of them.

## Entities

Each device gets sensors for what it measures, plus **Last measurement** (when the latest reading was taken, with that reading's flags as attributes) and diagnostics.

![KN-550BT sensors in Home Assistant: systolic, diastolic, pulse and last measurement, plus battery, last sync and stored readings as diagnostics](docs/images/entities.png)

_A KN-550BT in Home Assistant. Battery is normally disabled on this model, because firmware 3.0.8 doesn't report a level._

| Device type | Sensors | Attributes on "Last measurement" |
|---|---|---|
| Blood pressure | Systolic, Diastolic (mmHg), Pulse (bpm) | `irregular_heartbeat`, `body_movement`, `time_uncertain` |
| Glucose | Glucose (mg/dL; you can switch the display to mmol/L) | `time_uncertain` |
| Scales | Weight, Body fat, Muscle mass, Bone mass, Body water, Protein, Visceral fat, BMI | `user_slot`, `time_uncertain` |
| Thermometer | Body temperature (°C) | `time_uncertain` |
| Oximeter | Blood oxygen (%), Pulse (bpm), Perfusion index (%) | |

Diagnostics:

- **Stored readings:** how many readings the device holds, for devices that report it.
- **Last sync:** when Home Assistant last synced.
- **Battery:** disabled by default where the device doesn't report a level (KN-550BT firmware 3.0.8, the BG1 meters).

Some sensors stay "unknown" if the latest reading didn't include them, for example body fat after a weight-only weigh-in. Values stay as they are between syncs and through Home Assistant restarts.

`time_uncertain` means the device itself flagged the time as unreliable, for example after its clock was lost when the batteries were changed.

**Scales are shared.** The sensors show the latest weigh-in by anyone. `user_slot` tells you whose it was: the scale's internal user number from the iHealth app, with `0` meaning "not matched to a user". Use it in automations, as below.

## Automations

Each new reading fires an event named after what was measured:

- `ihealth_ble_blood_pressure`
- `ihealth_ble_glucose`
- `ihealth_ble_weight`
- `ihealth_ble_temperature`
- `ihealth_ble_spo2`

The event data holds the reading's values, using the same names as the sensors and attributes above, plus `measured_at`, `model` and `device_id`. The readings already stored on a device when you first set it up don't fire events. If you take several readings while away from Home Assistant, each one fires its own event at the next sync.

```yaml
triggers:
  - trigger: event
    event_type: ihealth_ble_blood_pressure
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.systolic >= 140 }}"
actions:
  - action: notify.notify
    data:
      message: >
        High blood pressure: {{ trigger.event.data.systolic }}/{{ trigger.event.data.diastolic }}
```

```yaml
# Only one person's weigh-ins from a shared scale
triggers:
  - trigger: event
    event_type: ihealth_ble_weight
    event_data:
      user_slot: 1
```

## Security and privacy

None of these devices uses Bluetooth pairing or encryption. Their only protection is a challenge-response handshake. Its secrets are the same for every unit of a model and ship inside iHealth's public SDK. This is a property of the devices, not of this integration. In practice:

- While a device is awake, anyone within Bluetooth range can connect and read every stored reading. This integration does exactly that.
- Readings travel in plain text, so a nearby radio sniffer can record them during any sync, including syncs with the iHealth app.
- Devices advertise with a fixed address, so anyone who has seen one once can recognise it again.

Diagnostics downloads leave out your readings and the device's address and name. Debug logs contain your readings, so don't post them unredacted.

## Troubleshooting

- **Device not discovered:** use it or press its button so it wakes up. Check that an adapter or proxy that supports connections is near it. If the iHealth app is open on a phone nearby, it may connect first and keep the device busy.
- **A reading didn't show up:** the device may have gone back to sleep before Home Assistant reached it. Devices with a memory hand it over at the next wake-up.
- **To share logs when reporting an issue:** enable debug logging for `custom_components.ihealth_ble`. The log then shows every byte sent and received.
- **Without Home Assistant:** [`scripts/ihealth_cli.py`](scripts/ihealth_cli.py) talks to a device from any Linux machine with `bleak`, using the same code.

## Disclaimer

This is not a medical device integration. It is not affiliated with or endorsed by iHealth Labs or Andon Health. Don't use it for diagnosis or treatment decisions.
