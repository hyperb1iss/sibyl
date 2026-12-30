# hyperb1iss.sibyl

Ansible collection for deploying Sibyl on a single host. It carries one role, `sibyl`, which
installs Docker, sets up a firewall, writes the Compose stack and its environment, and runs it under
a systemd unit.

**Before the first run,** connect the server to Tailscale and check that SSH works on its Tailscale
address. The role's firewall allows SSH only on that interface by default.

Install it straight from this repository, pinned to a release tag:

```yaml
# requirements.yml
collections:
  - name: https://github.com/hyperb1iss/sibyl.git#/infra/ansible
    type: git
    version: v1.11.0
```

```bash
ansible-galaxy collection install -r requirements.yml
```

Then apply the role `hyperb1iss.sibyl.sibyl` from a playbook. The
[single-host deployment guide](../../docs/deployment/ansible.md) covers the variables, the secrets
it needs, and operations.

The tag decides both the role and the image versions it deploys. To upgrade, change `version` and
install again with `--force`.
