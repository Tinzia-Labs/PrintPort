# Validation schemas

`compose-spec.json` is copied from the official
[Compose Specification repository](https://github.com/compose-spec/compose-spec), commit
`6b3a2a93e77c30ded1aa8264307e74d1208a6eae`, at `schema/compose-spec.json`.

SHA-256: `49eb9a1e1de41315949f302f8e6221bb42acd6038977f7c0974e38596ec4cdf6`.

The matching upstream license is `compose-spec-LICENSE`. CI validates every service Compose file
against this pinned schema without installing Docker or contacting a daemon. Update the schema only
from a reviewed Compose Specification commit and update the recorded commit and digest together.
