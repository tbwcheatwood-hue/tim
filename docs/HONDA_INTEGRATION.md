# Honda integration: provider, captures, and what is still blocked

T.I.M. stays the workspace. The two Honda profiles, the module scan, imported
recordings and the observed engine map are part of T.I.M. The upstream tool,
[HondaDiagnosticSuite](https://github.com/huhwhatbruh/HondaDiagnosticSuite), is
**not** part of this repository and is never bundled.

## Pinned upstream revision

| Item | Value |
| --- | --- |
| Repository | `https://github.com/huhwhatbruh/HondaDiagnosticSuite` |
| Pinned commit | `0626ee1c93b497a50c423524f5b55d516789a024` (2026-12-07) |
| Release checked in its documents | v0.8.3 |
| CLI | `hondascan -a <adapter> scan \| dtc \| live <ECU>` |
| Desktop app | `hondascan-gui` (wraps the same scanner) |
| Transports in its documents | SocketCAN, slcan, J2534 (GODIAG GD101), ELM327 and clones, K-line ISO 14230, `sim` |
| Structured output | JSON export and `--log` captures exist, but no stable JSON command-line contract is documented |
| License | GPL-3.0-or-later for its code; its vehicle database comes from Honda's diagnostic data and the GPL does not license Honda's rights |

Because no documented, stable machine interface was found, T.I.M. **does not
scrape its screen output and does not pass arguments to it**. Live Honda reads
stay blocked until such an interface exists. Import and replay are shipped and
tested.

## What T.I.M. ships

| Piece | File | Status |
| --- | --- | --- |
| Provider contract, read-only guard, adapter leases | `app/services/providers/contract.py` | Shipped |
| Generic OBD-II provider | `app/services/providers/generic.py` | Shipped, works today |
| Optional external Honda provider (JSON lines) | `app/services/providers/honda.py` | Shipped, needs a bridge the user installs |
| Provider chooser and switch | `app/services/providers/registry.py` | Shipped |
| Module scan | `app/services/module_scan.py` | Shipped |
| Capture import, compare, export | `app/services/capture_import.py` | Shipped |
| Observed engine map | `app/services/observed_map.py` | Shipped |

### Read-only boundary

`Request` refuses any operation outside `describe, scan, read_dtcs, read_live,
read_freeze, read_readiness, read_vin`, and refuses any name that contains a
write word. Unsupported names cannot reach a provider. There is no route,
voice command, AI tool or MCP tool that clears codes, runs tests, resets,
relearns, takes security access or flashes.

### One adapter owner

`contract.leases` holds one owner per adapter. `POST
/api/devices/{id}/provider/switch` cancels the provider, closes it and releases
the lease, in that order. A second owner that asks for the same adapter gets
`AdapterBusy` (HTTP 409).

### Optional bridge contract

The user installs a program and points `TIM_HONDA_PROVIDER` at it. T.I.M. starts
it with **no arguments** and speaks JSON lines on stdin/stdout:

```
-> {"op":"describe"}
<- {"ok":true,"api":"tim-honda-provider/1","read_only":true,
    "provider":{"id":"hds-bridge","label":"HondaDiagnosticSuite bridge","version":"0.8.3","transports":["socketcan","elm327"]}}
-> {"op":"scan","timeout_ms":8000}
<- {"ok":true,"modules":[{"key":"pgmfi","name":"PGM-FI","state":"answered",
     "latency_ms":12,"dtcs":{"stored":[{"code":"P0301","description":"..."}],"pending":[],"permanent":[]},
     "readiness":{"ready":false,"monitors":[{"name":"catalyst","status":"not ready"}]},"freeze":[]}]}
```

A bridge is rejected when it does not answer with `api: tim-honda-provider/1`,
when it does not declare `read_only: true`, when a module has an unknown state,
or when it does not answer within the timeout. T.I.M. then keeps the generic
provider and shows the reason. The bridge is the user's own build of a GPL
program; T.I.M. distributes no part of it.

## Capture format `tim-honda-capture/1`

```json
{
  "format": "tim-honda-capture/1",
  "kind": "scan" | "drive",
  "created_at": "2026-12-14T10:00:00Z",
  "vehicle": {"vin": "JHL…", "year": 1998, "make": "Honda", "model": "CR-V"},
  "provider": {"id": "hds-bridge", "version": "0.8.3", "source": "honda-enhanced"},
  "modules": [{"key": "pgmfi", "name": "PGM-FI", "state": "answered",
               "dtcs": {"stored": [{"code": "P0301", "description": "…"}]},
               "readiness": {"ready": false, "monitors": []}}],
  "samples": [{"t": 0.0, "rpm": 800, "load_pct": 20, "signals": {"coolant_temp_c": 88}}],
  "gaps": [[1.0, 5.0]]
}
```

Checks applied on import: the format id, `kind`, module states, ascending sample
times, finite numbers, at most 20 000 samples, and no write field or write
operation anywhere in the file. Time jumps of 1 s or more are kept as gaps and
never drawn as a straight line. The VIN is stored redacted (`JHL…3456`) and
export writes `VIN redacted`.

## Compatibility matrix

Evidence codes: **C** confirmed on the car, **S** simulator/fixture only,
**U** untested, **X** unsupported here.

| Vehicle | Adapter / transport | Generic OBD-II | Honda-enhanced | Import / replay | Note |
| --- | --- | --- | --- | --- | --- |
| 1998 CR-V (B20B) | ELM327, ISO 9141-2 K-line | S | X | S | Upstream lists older K-line generic support as simulator-tested only; Honda-specific K-line is incomplete. No CAN definition is applied. |
| 1998 CR-V | J2534 / SocketCAN | X | X | S | The car is not CAN; a CAN adapter cannot talk to it. |
| 2023 HR-V (2.0 L, US hint) | ELM327 over CAN 11-bit 500 kbit/s | S | U | S | Not in upstream's published table. The 2018 CR-V report does not transfer to this car. |
| 2023 HR-V | J2534 / SocketCAN | S | U | S | Modules are unverified until tested on this car. |
| Both | No adapter | S | X | S | The UI says "not queried", never "no faults". |

No row is **C**: no car and no compatible adapter were available for this work.
The two profiles therefore start on the generic provider, and every Honda
module shows as *not queried* with the reason.

## Automobile specification hints

The 2023 HR-V profile uses the U.S. release figure of a 2.0 L engine
(hondanews.com 2023 HR-V specifications) as a **hint only**. Market, trim,
drivetrain and VIN are the owner's to confirm in the profile.
