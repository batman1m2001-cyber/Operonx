"""Skills: ways of doing things an agent has, one folder each.

A **guide** is words the model reads when it needs them; a **procedure** is
fixed steps the agent runs as one tool. Both are a ``SKILL.md``: see
:mod:`operonx_agents.skills.skills`.
"""

from operonx_agents.skills.parse import Skill, SkillError, SkillProblem, Step
from operonx_agents.skills.skills import Collected, Skills, collecting

__all__ = ["Collected", "Skill", "SkillError", "SkillProblem", "Skills", "Step", "collecting"]
