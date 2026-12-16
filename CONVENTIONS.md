# Conventions

Standing rules of this project that an agent would not infer from the code. For coding and review agents.
The user owns this file. An agent may add a row marked `proposed`; it stands until the user approves it (mark
dropped) or refuses it (row and its test removed). No agent rewords or removes an existing row. A test that guards an
entry names its id in a comment. `enforced by: test` means the rule has an effect a test checks exactly;
`enforced by: review` means a reviewer checks the diff against it.

| id | Rule | Why | Enforced by |
| --- | --- | --- | --- |
| `services-locked-down` | Every session service runs with a read-only root, drops all capabilities and adds only the ones `check-sandbox` lists for it, is never privileged or on the host network, mounts no Docker socket, and keeps `no-new-privileges` (the rootless daemon alone has the exceptions `check-sandbox` lists). | The container is the security boundary; an agent fixing a start-up failure loosens one of these. | test (the rendered session configuration) |
| `single-uplink` | Only the egress proxy joins the uplink network; the agents' network is internal and only the forwarder publishes ports. The daemon has its own direct network only when the user sets `SANDBOX_DAEMON_EGRESS=direct`; agents never join it. | All traffic must pass the allowlist. | test (the rendered session configuration) |
| `keys-only-ssh` | SSH key files are mounted only into the ssh services, read-only; agents get only the ssh-agent's socket, read-only, never key files. | Agents must never hold keys. | test (the rendered session configuration) |
| `agent-writable-paths` | An agent can write only the project, the two agents' state volumes and the cache; the reference folder and `.sandbox` are read-only. | The user's configuration and other projects must be out of an agent's reach. | test (the rendered session configuration) |
| `released-images-only` | Session services run released images from the registry, never a local build. | A session must run what was published and pinned. | test (the rendered session configuration) |
