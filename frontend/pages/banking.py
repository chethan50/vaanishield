"""Helpers for the existing synthetic banking dashboard."""


def load_dashboard_context(api):
    """Read the authenticated self-service dashboard context."""
    return api.get_my_context()


def render_demo_scope_notice(st, feature="Banking"):
    """Retired banner: the dashboard now shows a single subtle demo-data badge in the header."""
    return None

