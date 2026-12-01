---
id: agent
name: Agents, Software and Security
version: 1
match: \b(agent|agents|software testing|cybersecurity|prompt injection|tool use)\b
---
This adds to the base reviewer skill; it overrides nothing in it.

Check tool permissions, environment resets, stopping conditions and budgets.
For multi-agent work, distinguish extra compute from the effect of cooperation.
For memory and learning, verify separation between the tasks used to build
the memory and those used to evaluate it. For security, check the stated
threat model, attacker access and independent verification of outcomes.

## Do not demand
Do not execute untrusted artifacts to test a claim without authorization.
Do not generalize success in a sandbox to deployment without evidence.
