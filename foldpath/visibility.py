def visible(change, edition):
    edges = tuple(edge for edge in (change.before, change.after) if edge is not None)
    return not (edition.policy.hide_dot and edges and all(edge.name.startswith('.') for edge in edges))
