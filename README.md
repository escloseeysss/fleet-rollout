![Fleet Rollout](assets/cover.svg)

[![CI](https://github.com/escloseeysss/fleet-rollout/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/escloseeysss/fleet-rollout/actions/workflows/ci.yml)

An Ansible playbook for rolling out a single executable to an existing fleet of systemd HTTP services. A healthy response from the wrong build triggers a rollback.

## Run a failure drill

Use Python 3.13–3.15 on Linux or macOS. After installing Ansible the drill runs offline, without SSH, sudo or systemd.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
make test
```

[The drill](tests/drill.py) runs the playbook against four local inventory aliases. Each has a temporary release tree and an HTTP server that loads the active version on restart. File transfer, digest checks, symlink changes and HTTP probes use real Ansible modules. The supervisor is simulated.

| Attempt | Canary | Next pair | Last host |
| --- | --- | --- | --- |
| Wrong digest, unsafe ID or existing lock | Rejected before staging | Untouched | Untouched |
| Upgrade v1 to v2 | v2 | v2, v2 | v2 |
| Repeat v2 | No changes | No changes | No changes |
| Reuse v2 with new bytes | Rejected | Untouched | Untouched |
| Canary returns 503 | Back to v2 | Untouched | Untouched |
| One peer serves a stale version | v3 | Both back to v2 | Untouched |

## Rollout contract

The [play](deploy.yml) uses inventory order, one canary, then batches of two. Each host acquires a directory lock and verifies the previous release before switching. Both the controller artifact and the staged file must match a trusted SHA-256 digest. Version names are immutable.

The [role](roles/release/tasks/main.yml) swaps the `current` symlink atomically. A restart is required only when the link changes. A successful probe requires HTTP 200 and a JSON body such as `{"ready":true,"version":"v2"}`. If one member fails, the role reverts changed hosts in that batch, verifies their prior versions and fails the play. Earlier healthy batches stay deployed.

## Prepare a staging fleet

1. Provision Debian or Ubuntu hosts with systemd and a Python version supported by the pinned Ansible release. A root-owned `/srv/catalog/releases/v1` executable with mode `0555` must already be running via an absolute symlink at `/srv/catalog/current`. Keep both directories root-owned and unwritable by the service account. See the [example unit](examples/catalog.service).
2. Copy [inventory/example.yml](inventory/example.yml) to `inventory/local.yml`. Set the first host deliberately. Test SSH and privilege escalation. Ensure the fleet has capacity for two concurrent restarts and that traffic routing respects readiness.
3. Place the new executable in `artifacts/` on the controller. Obtain its SHA-256 from the trusted build manifest and export it as `RELEASE_SHA256`. Review the host list before applying.

```sh
ansible-playbook -i inventory/local.yml deploy.yml --list-hosts
ansible-playbook -i inventory/local.yml deploy.yml \
  -e release_id=v2 -e "release_file=$PWD/artifacts/catalog" \
  -e "release_sha256=${RELEASE_SHA256:?set the trusted digest}"
```

Serialize runs per fleet in CI. The per-host lock covers one batch. Transport loss or controller interruption can leave a stale lock and a partially applied release. Inspect `current`, the service journal and `/ready` before clearing a lock. Old binaries remain available for recovery. The playbook does not drain a load balancer, perform migrations or support check mode.
