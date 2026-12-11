# Feature Map

Teaches agents where every feature is and how to reach it, so a vague report ("the sidebar is laggy", a screenshot with "???") can be mapped to code and to a reproduction path.

Rules:
- A change that adds, moves, renames or removes a feature, route, shortcut or selector updates this file in the same work unit.
- If you could not find a feature quickly with this map, fix the map.
- Start with the 3 to 5 most important features. Grow it as work touches new areas.

Entry format:

## <Feature name>
- What it is (user point of view):
- Sub-features:
- How to reach it in the UI:
- Keyboard shortcuts:
- Selectors for programmatic control (test ids, data attributes):
- Code location:
- Backend / API involved:
- Known pitfalls:
