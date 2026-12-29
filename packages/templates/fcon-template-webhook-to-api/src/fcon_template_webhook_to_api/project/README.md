# Webhook to API

A Feather Connect project started from the template `webhook-to-api`: a system tells the hub that a
record changed by a webhook, a call to the hub's address signed with a secret the two share; the hub
fetches the record from the system's JSON web API and writes it to a second API. Its example takes
the word of ERP 1, the simulated ERP that comes with Feather Connect's checkout, that a material
changed, fetches the material from ERP 1 and sets it as an item of POS 1, the simulated point of
sale. It is yours to change: a later version of the template never changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `materials-to-pos` | the dataset `materials`: each material a webhook names, fetched from the ERP | the route `items-to-pos` | `PUT /api/items/{material}` at the POS |

- The webhook's address is `POST /hooks/<your package>.materials` on the hub. Its body names the
  material, `{"id": "evt-1", "key": "TEA-001"}`: `id` is the event's own id, so the same event sent
  twice is taken once; several events may be sent in one call as a list.
- Each call is signed: an HMAC-SHA256 of its exact body, made with the secret `erp_webhook`, in the
  header `X-Fcon-Signature: sha256=<hex>`. The hub answers every call it can't verify 401 and takes
  nothing from it.
- The hub fetches each named material from the ERP at `/api/materials/{material}`, keeps it, and
  sets it at the POS. The flow has no schedule: each webhook starts it.
- A material the ERP answers "not found" for is deleted from the hub; the POS keeps its item, since
  the route does not send deletes.
- To take another system's webhook, change the path of one record (`one=`), the key and the route in
  `src/<your package>/flows.py`.

| Connection | Side | Signs in with |
|---|---|---|
| `erp` | read | OAuth2 client details: a client id and secret; and the webhook's secret `erp_webhook` |
| `pos` | write | OAuth2 refresh token: a client id and secret, and the refresh token |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the settings, in git: ERP 1's and POS 1's addresses, no secret
fcon.local.example.toml   copy it to fcon.local.toml (git-ignored): the secrets and your own values
src/webhook_to_api/       the flow and the route's transform (flows.py)
tests/                    the tests, with simulated ERP records: fcon test
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. ERP 1 and POS 1 are the simulated ERP and POS that come with the checkout. ERP 1 sends no
webhooks itself: step 9 signs and sends one by hand, as the ERP would.

### Part 1: run it on your machine

A local run takes no webhook: it reads the ERP's whole list once, as if every material had been
named, so you can see the fetch and the write work before you put the project on a server.

**1. Name the checkout, and the `fcon` command.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
```

**2. Start the simulator** in a window of its own, and leave it running:

```powershell
docker compose -f "$checkout\simulator\compose.yaml" up --build    # ERP 1 and POS 1 on http://127.0.0.1:8131
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\materials-webhook; Set-Location D:\Trials\materials-webhook
fcon new --template webhook-to-api
```

**4. Check it and run its tests.**

```powershell
fcon check
fcon test
```

**5. Give your secrets.** Copy the example; ERP 1 and POS 1 take its made-up values as they are:

```powershell
Copy-Item fcon.local.example.toml fcon.local.toml
```

**6. Run the flow.** The simulator's token addresses are plain http, so allow a sign-in there, in
this window only:

```powershell
$env:FCON_SIGN_IN_ALLOW_HTTP = "true"
fcon run materials-to-pos
```

It says what it read and delivered: 5 materials. POS 1's control page, `http://127.0.0.1:8131/`,
lists the 5 items, `TEA-001` "Masala tea" among them.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\materials-webhook-0.1.0.fcon` to
the administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `erp` | `read.sign_in` | `client_details` |
| `erp` | `read.base_url` | the ERP's address, such as `http://simulator:8131/systems/erp-1/` |
| `erp` | `read.token_url` | its token address, such as `http://simulator:8131/systems/erp-1/oauth/token` |
| `erp` | `read.client_id`, secret `read.client-secret` | the client's details |
| `erp` | secret `erp_webhook` | the webhook's secret, the same value the ERP signs with: `fcon connections set-secret erp erp_webhook` |
| `pos` | `write.sign_in` | `refresh_token` |
| `pos` | `write.base_url` | the POS's address, such as `http://simulator:8131/systems/pos-1/` |
| `pos` | `write.token_url` | its token address, such as `http://simulator:8131/systems/pos-1/oauth/token` |
| `pos` | `write.client_id`, secrets `write.client-secret` and `write.refresh-token` | the client's details and the refresh token |

A trial on the simulator signs in over plain http, which the server and the worker must both
allow, for a trial only: `FCON_SIGN_IN_ALLOW_HTTP=true` in `deploy/.env` reaches the worker, and a
file beside `compose.yaml`, such as `compose.http.yaml`, gives it to the server, so the connection's
page takes the simulator's addresses (name both files in every `docker compose` command):

```yaml
services:
  server:
    environment:
      FCON_SIGN_IN_ALLOW_HTTP: "true"
```
 Then switch the version on, test the connections, and switch the
flow on under **Flows**.

**7. Change a material.** On the simulator's control page, rename ERP 1's `TEA-001` to "Masala chai".

**8. Name the hub's address and the secret**, the value set on the connection `erp`:

```powershell
$hub = "https://hub.example.com"           # your server's address
$secret = "the-webhook-secret"             # the value of erp_webhook
```

**9. Send the webhook**, signed as the ERP would sign it:

```powershell
$body = '{"id": "evt-1", "key": "TEA-001"}'
$hmac = New-Object System.Security.Cryptography.HMACSHA256 (,[Text.Encoding]::UTF8.GetBytes($secret))
$signature = "sha256=" + (($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body)) | ForEach-Object { $_.ToString("x2") }) -join "")
Invoke-RestMethod -Method Post -Uri "$hub/hooks/materials-webhook.materials" -ContentType "application/json" -Headers @{ "X-Fcon-Signature" = $signature } -Body $body
```

The hub answers that it took 1 event. Within a moment POS 1's control page shows `TEA-001` as
"Masala chai". A call with a wrong signature is answered 401, and nothing changes.
