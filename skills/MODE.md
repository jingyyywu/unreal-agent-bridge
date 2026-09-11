# Operating Mode Switch

<!-- The line below is the switch. Agents parse the line starting with "MODE:". -->

MODE: DEVELOPMENT

## How to change it

Edit the `MODE:` line above. Exactly two values are valid (case-sensitive):

| Value | Meaning |
|---|---|
| `DEVELOPMENT` | The tool is being built and dogfooded by its developer. The agent designs the ideal solution first; if the bridge lacks a capability, it reports the gap and proposes extending the bridge (C++ changes welcome). Workarounds require explicit user approval and are never harvested into the recipe library. |
| `RELEASE` | The tool is in end users' hands. The toolset is frozen: the agent uses only what the bridge and recipe library already provide, and must NOT modify the plugin, the skills, or the bridge. If something cannot be done correctly with available tools, the agent says so plainly instead of improvising around it. |

Full behavior definitions: SKILL.md section 0.5.

Anything other than these two values (typos included) must be treated by
agents as `RELEASE` -- the safe default is the restrictive one.
