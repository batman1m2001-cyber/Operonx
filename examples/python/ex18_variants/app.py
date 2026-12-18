"""The project: one door, two compiled greeters.

`operonx.toml` names this function with `[project] app = "app:ex18_variants"`;
this is where a reader sees which graph runs behind which door and what the
door binds per variant. The request picks the variant: `?variant=`.
"""

from greet import styles
from greet.graph import greet

from operonx.app import ServiceOp, env, http, operon


@operon("ex18-variants", description="One HTTP door, two compiled greeters: ?variant= picks one.")
def ex18_variants():
    ServiceOp(
        "greet",
        http("POST", "/greet", port=env("HTTP_PORT", 8018)),
        graph=greet,  # @graph greet(style, sign_off): each variant binds both
        variants={
            "formal": dict(style=styles.formal, sign_off="Regards"),
            "casual": dict(style=styles.casual, sign_off="Cheers"),
        },
        # ?variant=formal|casual picks one (formal when absent)
        description="POST /greet?variant=formal|casual with a JSON name; the reply is that style's greeting.",
    )
