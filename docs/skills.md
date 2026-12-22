# Skills

The operator-owned manifest in backend/relay/skills.py defines versioned instructions, bilingual keyword triggers and required tool names. At most four matching instruction sets enter a turn. Required tools must be in the intersected catalog. Every call still uses Worker and ToolRouter. Operators can further restrict the list with RELAY_AGENT_PROFILE. Edit the trusted manifest, bump the version, test the matches and restart workers to release a revision.

| Skill | Needed capability | Verification boundary |
|---|---|---|
| deep-research | Nexus search and extraction | Source identities and passage presence |
| academic | Same Nexus capability | No automatic peer review validation |
| data-analysis | sandbox.run | Needs isolated runner |
| coding | sandbox.run | Needs isolated runner |
| document | workspace.artifact | DOCX and PDF parsing |
| presentation | workspace.artifact | PPTX opens with slides |
| spreadsheet | workspace.artifact | CSV text and XLSX readback |

Instructions guide the model. Matching a skill does not establish quality or grant additional rights. Dynamic loading of third-party scripts and arbitrary skill packages is deliberately unavailable.
