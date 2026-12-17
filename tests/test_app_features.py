"""Dashboard route table: the dispatcher serves only core routes, and the menu."""

import ast
import inspect
import itertools
import re
import socket
import textwrap
import unittest

import ternguard.app as app_module
from ternguard import app_features
from ternguard.app import SafetyApp
from ternguard.core import serving


class RefusedBodyTests(unittest.TestCase):
    """A refused POST is answered before its body is read; the rest is read before the connection closes."""

    def pair(self, sent):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        theirs.sendall(sent)
        theirs.shutdown(socket.SHUT_WR)
        return ours, theirs

    def test_the_unread_body_is_read_and_our_side_stops_sending(self):
        ours, theirs = self.pair(b"x" * 4096)

        serving._discard_unread_body(ours)

        self.assertEqual(theirs.recv(1), b"")
        self.assertEqual(ours.recv(1), b"")  # nothing left unread

    def test_a_body_over_the_limit_is_left(self):
        ours, _ = self.pair(b"x" * 4096)

        serving._discard_unread_body(ours, limit=1024)

        self.assertEqual(len(ours.recv(8192)), 4096 - 1024)


class FeatureTableTests(unittest.TestCase):
    def test_patterns_match_exact_paths_and_subtrees(self):
        core = app_features.is_core
        for method, path in (("GET", "/"), ("GET", "/runs/x"), ("GET", "/static/x"), ("POST", "/run"),
                             ("POST", "/configuration/save")):
            self.assertTrue(core(method, path), path)
        for method, path in (("GET", "/runs/"), ("GET", "/run"), ("GET", "/sessions/fragment"),
                             ("POST", "/runs"), ("POST", "/sessions/x"), ("GET", "/no-such-page")):
            self.assertFalse(core(method, path), path)

    def test_the_menu_lists_the_five_core_pages(self):
        self.assertEqual([entry.href for entry in app_features.menu()],
                         ["/", "/runs", "/sessions", "/integrate", "/configuration"])
        self.assertEqual(app_features.active_entry("/runs/abc").href, "/runs")
        self.assertEqual(app_features.active_entry("/").href, "/")
        self.assertIsNone(app_features.active_entry("/no-such-page"))


def _regex_samples(pattern):
    """Paths a route regex accepts, one per alternative."""
    text = pattern.pattern.strip("^$").replace(r"(?<!\.json)", "").replace("\\.", ".")
    text = re.sub(r"\(\[\^/\]\+\??\)", "x", text)
    parts = re.split(r"(\([^()]*\))", text)
    choices = [part[1:-1].split("|") if part.startswith("(") else [part] for part in parts]
    return ["".join(combo) for combo in itertools.product(*choices)]


def dispatcher_routes():
    """(method, sample path) for every path check and route regex in ``do_GET`` and ``do_POST``."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(SafetyApp.handler_class)))
    found = set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef) or function.name not in ("do_GET", "do_POST"):
            continue
        method = function.name[3:]
        exact, prefixes, suffixes = set(), set(), {""}
        for node in ast.walk(function):
            if isinstance(node, ast.Compare):
                for operand in [node.left, *node.comparators]:
                    exact.update(c.value for c in ast.walk(operand)
                                 if isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value.startswith("/"))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
                literal = node.args[0]
                if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                    if node.func.attr == "startswith":
                        prefixes.add(literal.value)
                    elif node.func.attr == "endswith":
                        suffixes.add(literal.value)
            elif isinstance(node, ast.Name) and re.fullmatch(r"_[A-Z_]+_ROUTES?", node.id):
                value = getattr(app_module, node.id)
                for pattern in ([value] if isinstance(value, re.Pattern) else [p for _, p in value]):
                    for sample in _regex_samples(pattern):
                        assert pattern.match(sample), (node.id, sample)
                        found.add((method, sample))
        found.update((method, path) for path in exact)
        found.update((method, f"{prefix}x{suffix}") for prefix in prefixes for suffix in suffixes)
    return found


class DispatcherClassificationTests(unittest.TestCase):
    def test_the_parser_sees_the_dispatcher(self):
        routes = dispatcher_routes()
        for expected in (("GET", "/static/x"), ("POST", "/run"), ("GET", "/sessions/x"), ("GET", "/integrate"),
                         ("POST", "/sessions/review")):
            self.assertIn(expected, routes)

    def test_every_dispatcher_route_is_core(self):
        removed = {("GET", path) for path in app_features.REMOVED_GET}
        unclassified = sorted(route for route in dispatcher_routes() - removed if not app_features.is_core(*route))
        self.assertEqual(unclassified, [], "add the route to CORE_GET/CORE_POST in app_features.py")


if __name__ == "__main__":
    unittest.main()
