# Where Printport changes are made

From **0.9.0-beta.2**, this public repository is the only source of Printport's application code, tests and public
documentation. Changes are made here, through pull requests, and released from here.

- **Earlier development** (up to and including 0.9.0-beta.1) took place in a private repository. Its history is
  kept there, unchanged. It is not published and it is not used to update this repository.
- **No re-export.** The beta.1 tree was copied from the private repository once. Copying it again would overwrite
  the changes made here since, so that copy step is retired for application code.
- **Documentation** lives under `docs/` in this repository. Files that once lived in a separate documentation
  folder keep their names; links point at `docs/`.
- **Deployment notes** that describe one particular installation (host names, addresses, owner-specific procedures)
  are not part of this repository and are never added to it.

To upgrade an existing installation, see [UPGRADE](UPGRADE.md).
