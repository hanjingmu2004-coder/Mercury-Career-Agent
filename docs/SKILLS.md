# Career Skills architecture

References: [Agent Skills specification](https://agentskills.io/specification) and [Agent Harness Engineering: A Survey](https://openreview.net/pdf?id=eONq7FdiHa). The skills subsystem follows the portable directory/instruction pattern and the existing ETCLOVG boundaries. It is not an unrestricted third-party skill loader.

## Tool versus skill

A tool is an atomic typed operation (for example resumes.match). A skill is a versioned procedure composed of one or more registered tools, evidence prerequisites and domain instructions. ReWOO composes skills into a plan; LATS orders ready steps and reflective memory contributes bounded priorities. A skill never grants privileges.

## Package layout

```text
mercury/skills/
  registry.py
  bundles/
    resume-master/
      SKILL.md
      workflow.json
      assets/resume-outline.md
    interview-preparation/
      SKILL.md
      workflow.json
      references/practice-checklist.md
```

The SKILL.md uses a valid Agent Skills frontmatter subset (name, description, metadata.version), followed by instructions. The Mercury-specific workflow.json declares exact inputs, registered tools, ordered steps, symbolic input/step references, evidence prerequisites, output and optional resource names. No client-supplied code, executable scripts, arbitrary filesystem paths, or unreviewed remote packages are supported.

## Progressive disclosure

1. Discovery reads bounded frontmatter only and exposes name, version, description and account enablement.
2. Activation loads the selected instructions and validated manifest. The compiler resolves symbolic inputs and emits ReWOO evidence steps; selected procedure instructions enter relevant model prompts, not every prompt.
3. Declared assets/references are loaded only where needed for selected generation or explicit inspection. The integrity digest includes resource content, so activation checks its hashes without placing unrelated skill content in the model context.

| Skill | Registered operations |
|---|---|
| resume-master | resumes/generate |
| job-discovery | jobs.search |
| resume-fit | resumes.match |
| resume-tailoring | resumes/tailor, dependent on fit evidence |
| application-draft | applications |
| interview-preparation | human.submission, interviews |
| public-web-research | web.search, requiring separate approval |

Full career plans share a master resume and compose fit, tailoring, application and interview skills per selected job. Master-resume and public-web-research are also independent plan objectives.

## Governance and lifecycle

Catalog enablement is account scoped and does not override tool policy. Disabling a skill blocks its activation and pinned plan steps and revokes affected active grants. Exact version and full bundle digest are stored in each plan step; changed resources/instructions require a new plan, not silent migration. Capability hashes include skill pins. Existing pre-skill plans use their existing tool contracts. Disabling a skill does not disable its individual tools when explicitly invoked through their ordinary approval path.

SkillActivated and SkillPolicyChanged hooks audit plan activation and policy changes; traces and mid-term plan memory contain skill versions and step IDs. New reflection evidence records the skill pin when present. LATS reflection operates on the compiled tools; verified procedural memory can guide their ordering but cannot modify trusted skill packages or grant rights.

## Interfaces

- GET /api/skills: discovery metadata.
- GET /api/skills/{name}: selected instructions and workflow.
- GET /api/skills/{name}/resource?path=...: declared bounded resource.
- POST /api/skills/policy: account enablement.

Console → Skills supports inspect, resource loading and enable/disable. Agent Planning shows activated skills and versions. Newly created plan steps must pass both skill pin verification and existing tool/approval/sandbox validation. Tests cover lazy discovery, composition, account scope, resource boundary, version change, grant revocation and external permission separation.
