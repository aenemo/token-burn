"""Model labels shared by the readers that file usage under Other providers.

A row there names the harness, the provider and the model, so a jjs-ai request made through Filament is
tellable from the same model made through opencode or Pi: <harness>/<provider>/<model>[-effort].
The effort suffix is part of the label, so the row's separate effort field stays empty and the dashboard
does not show the effort twice.
"""


def harness_label(harness, provider, model, effort=""):
    """'filament/jjs-ai/jjs-agent' or 'pi/jjs-ai/jjs-agent-high'. Never empty."""
    parts = [
        p.strip()
        for p in (harness, provider, model)
        if isinstance(p, str) and p.strip()
    ]
    label = "/".join(parts) or "unknown"
    e = effort.strip().lower() if isinstance(effort, str) else ""
    if e and e != "default":
        label += "-" + e
    return label


def split_suffix(name, base):
    """('jjs-agent-xhigh', 'jjs-agent') -> ('jjs-agent', 'xhigh'), else (name, '').

    The suffix is taken only when it follows the base model and a hyphen, so a real model name that ends
    in a word such as '-max' is never mistaken for an effort.
    """
    name = name.strip() if isinstance(name, str) else ""
    base = base.strip() if isinstance(base, str) else ""
    if base and name.startswith(base + "-"):
        return base, name[len(base) + 1 :].strip().lower()
    return name, ""
