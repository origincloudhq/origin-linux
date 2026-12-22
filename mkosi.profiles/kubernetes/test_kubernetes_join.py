#!/usr/bin/env python3
"""Tests of the node's join script, mkosi.extra/usr/libexec/origin/kubernetes-join.

    python3 -m unittest discover -s mkosi.profiles/kubernetes -p 'test_*.py'

Calls no network and no kubeadm: both are stand-ins.
"""

import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "mkosi.extra/usr/libexec/origin/kubernetes-join"
loader = importlib.machinery.SourceFileLoader("kubernetes_join", str(SCRIPT))
spec = importlib.util.spec_from_loader("kubernetes_join", loader)
kj = importlib.util.module_from_spec(spec)
loader.exec_module(kj)

CLUSTER = "projects/shop-123456/regions/eu-central1/clusters/cls-4uQeVj5tqzW"
# A node's user data, as the Kubernetes service writes it.
NODE_USER_DATA = (
    "#cloud-config\n# Origin Cloud Kubernetes node\n"
    f"# ORIGINCLOUD_KUBERNETES_CLUSTER=//kubernetes.origincloudapis.eu/{CLUSTER}\n"
)
TOKEN = "abcdef.0123456789abcdef"
CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def answer_body(**changes):
    body = {
        "endpoint": "https://203.0.113.10:6443",
        "clusterCaCertificate": CA,
        "token": TOKEN,
        "expireTime": "2026-12-17T12:15:00.123456789Z",
    }
    body.update(changes)
    return json.dumps(body).encode()


class UserData(unittest.TestCase):
    def test_a_node_s_user_data_names_its_cluster(self):
        self.assertEqual(kj.cluster_from_user_data(NODE_USER_DATA), CLUSTER)

    def test_other_user_data_is_not_a_node_s(self):
        for text in ["", "#cloud-config\nruncmd: [true]\n", "#!/bin/sh\necho hi\n"]:
            self.assertIsNone(kj.cluster_from_user_data(text))

    def test_the_credential_goes_to_the_kubernetes_api_only(self):
        for name in [
            f"//kubernetes.example.com/{CLUSTER}",
            f"//evil.example/{CLUSTER}",
            f"https://kubernetes.origincloudapis.eu/{CLUSTER}",
            f"//kubernetes.origincloudapis.eu.example.com/{CLUSTER}",
            f"//kubernetes.origincloudapis.eu@example.com/{CLUSTER}",
        ]:
            with self.subTest(name=name), self.assertRaises(kj.JoinError):
                kj.cluster_from_user_data(NODE_USER_DATA.replace(
                    f"//kubernetes.origincloudapis.eu/{CLUSTER}", name))

    def test_a_name_that_is_not_one_cluster_is_refused(self):
        for suffix in ["/nodePools/np-1", ":delete", "?x=1", "#x", "/../../x"]:
            with self.subTest(suffix=suffix), self.assertRaises(kj.JoinError):
                kj.cluster_from_user_data(NODE_USER_DATA.replace(CLUSTER, CLUSTER + suffix))
        with self.assertRaises(kj.JoinError):
            kj.cluster_from_user_data(NODE_USER_DATA + NODE_USER_DATA.splitlines()[2] + "\n")
        with self.assertRaises(kj.JoinError):
            kj.cluster_from_user_data("#cloud-config\n# Origin Cloud Kubernetes node\n")


class Http(unittest.TestCase):
    def request(self):
        return kj.urllib.request.Request("https://kubernetes.origincloudapis.eu/x", method="POST")

    def error(self, code, message="no"):
        body = io.BytesIO(json.dumps({"error": {"message": message}}).encode())
        return urllib.error.HTTPError("https://x", code, "x", {}, body)

    def opener(self, *outcomes):
        calls = []

        class Response(io.BytesIO):
            pass

        def open_(request, timeout):
            calls.append(request)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return Response(outcome)

        return open_, calls

    def test_network_errors_and_5xx_are_retried(self):
        opener, calls = self.opener(
            urllib.error.URLError("refused"), self.error(503), self.error(429), b"ok")
        body = kj.call(self.request(), deadline=1e9, opener=opener, sleep=lambda s: None)
        self.assertEqual(body, b"ok")
        self.assertEqual(len(calls), 4)

    def test_a_refusal_is_final_and_says_why(self):
        opener, calls = self.opener(self.error(400, "a token was issued to this instance already"))
        with self.assertRaises(kj.JoinError) as raised:
            kj.call(self.request(), deadline=1e9, opener=opener, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertIn("issued to this instance already", str(raised.exception))

    def test_retries_stop_at_the_deadline(self):
        opener, calls = self.opener(*[self.error(503)] * 10)
        with self.assertRaises(kj.JoinError):
            kj.call(self.request(), deadline=5, opener=opener, sleep=lambda s: None, now=lambda: 0)
        # Waits of 2 and 4 s fit before the deadline, 8 doesn't.
        self.assertEqual(len(calls), 3)

    def test_the_credential_and_the_token_are_asked_for_as_documented(self):
        opener, calls = self.opener(
            b"session", json.dumps({"access_token": "credential"}).encode(), answer_body())
        credential = kj.instance_credential(1e9, opener=opener)
        answer = kj.generate_join_token(CLUSTER, credential, 1e9, opener=opener)
        session, token, join = calls
        self.assertEqual((session.get_method(), session.full_url),
                         ("PUT", "http://169.254.169.254/latest/api/token"))
        self.assertEqual(token.get_header("X-origincloud-metadata-token"), "session")
        self.assertEqual(token.full_url,
                         "http://169.254.169.254/latest/meta-data/service-account/token")
        self.assertEqual((join.get_method(), join.full_url), (
            "POST", f"https://kubernetes.origincloudapis.eu/v1beta1/{CLUSTER}:generateNodeJoinToken"))
        self.assertEqual(join.get_header("Authorization"), "Bearer credential")
        self.assertEqual(answer.token, TOKEN)


class Redirects(unittest.TestCase):
    """A redirect isn't followed: urllib would send the Authorization header on."""

    def test_a_redirect_is_final_and_sends_the_credential_nowhere(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            request = kj.urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/join", method="POST", data=b"{}",
                headers={"Authorization": "Bearer credential"})
            with self.assertRaises(kj.JoinError) as raised:
                kj.call(request, deadline=1e9, sleep=lambda s: None)
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn("302", str(raised.exception))
        self.assertEqual(seen, [("/join", "Bearer credential")])


class Answers(unittest.TestCase):
    def test_an_answer_is_read_and_never_shows_its_token(self):
        answer = kj.Answer(answer_body())
        self.assertEqual(answer.endpoint, "https://203.0.113.10:6443")
        self.assertEqual(answer.expire_time, datetime(2026, 12, 17, 12, 15, 0, 123456, timezone.utc))
        self.assertNotIn(TOKEN.split(".")[1], repr(answer))

    def test_an_ipv6_endpoint_is_read(self):
        self.assertEqual(kj.Answer(answer_body(endpoint="https://[2001:db8::1]:6443")).endpoint,
                         "https://[2001:db8::1]:6443")

    def test_an_answer_that_is_not_an_object_is_refused(self):
        with self.assertRaises(kj.JoinError):
            kj.Answer(b"[]")

    def test_a_bad_answer_is_refused_without_its_token(self):
        for changes in [
            {"endpoint": "http://203.0.113.10:6443"},
            {"endpoint": "https://x/path?y"},
            {"clusterCaCertificate": "not pem"},
            {"token": "not-a-token " + TOKEN},
            {"expireTime": "soon"},
            {"token": ""},
        ]:
            with self.subTest(changes=changes), self.assertRaises(kj.JoinError) as raised:
                kj.Answer(answer_body(**changes))
            self.assertNotIn(TOKEN.split(".")[1], str(raised.exception))


class Join(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.run_dir = os.path.join(self.dir, "run", "origin-kubernetes-join")
        self.etc = os.path.join(self.dir, "etc", "kubernetes")
        self.bootstrap = os.path.join(self.etc, "bootstrap-kubelet.conf")
        self.kubelet_conf = os.path.join(self.etc, "kubelet.conf")
        self.answer = kj.Answer(answer_body())
        self.commands = []

    def kubeadm(self, outcomes):
        outcomes = list(outcomes)

        def run(command, check):
            self.commands.append(command)
            if command[1] == "join":
                # What kubeadm does: its preflight refuses a bootstrap
                # kubeconfig that exists (os.Stat, through a link), it writes
                # one through the link, then removes the link alone.
                if os.path.exists(self.bootstrap):
                    return SimpleNamespace(returncode=1)
                with open(self.bootstrap, "w") as f:
                    f.write(TOKEN)
                os.remove(self.bootstrap)
                ok = outcomes.pop(0)
                if ok:
                    with open(self.kubelet_conf, "w") as f:
                        f.write("kubelet")
                return SimpleNamespace(returncode=0 if ok else 1)
            if os.path.lexists(self.bootstrap):  # kubeadm reset
                os.remove(self.bootstrap)
            return SimpleNamespace(returncode=0)

        return run

    def join(self, outcomes, clock=lambda: NOW):
        try:
            kj.join(self.answer, run_dir=self.run_dir, bootstrap=self.bootstrap,
                    kubelet_conf=self.kubelet_conf, run=self.kubeadm(outcomes), clock=clock)
        finally:
            self.left_behind = self.files_with_token()
            kj.clean_up(self.run_dir, self.bootstrap)

    def files_with_token(self):
        found = []
        for root, _, files in os.walk(self.dir):
            for name in files:
                path = os.path.join(root, name)
                if os.path.islink(path):
                    continue
                with open(path) as f:
                    if TOKEN in f.read():
                        found.append(os.path.relpath(path, self.dir))
        return sorted(found)

    def test_the_token_is_written_only_under_run(self):
        self.join([True])
        self.assertEqual(self.commands[0][:3], ["kubeadm", "join", "--config"])
        self.assertTrue(self.commands[0][3].startswith(self.run_dir))
        self.assertTrue(all(p.startswith("run/") for p in self.left_behind), self.left_behind)
        self.assertIn("run/origin-kubernetes-join/bootstrap-kubelet.conf", self.left_behind)
        self.assertFalse(any(p.startswith("etc/") for p in self.left_behind))
        self.assertFalse(os.path.lexists(self.bootstrap))
        self.assertFalse(os.path.exists(self.run_dir))
        self.assertEqual(self.files_with_token(), [])

    def test_the_join_files_are_private_and_name_the_answer(self):
        config = kj.write_join_files(self.run_dir, self.answer)
        self.assertEqual(os.stat(self.run_dir).st_mode & 0o777, 0o700)
        with open(config) as f:
            join = json.load(f)
        self.assertEqual(os.stat(config).st_mode & 0o777, 0o600)
        self.assertEqual(join["kind"], "JoinConfiguration")
        self.assertEqual(join["discovery"]["tlsBootstrapToken"], TOKEN)
        with open(join["discovery"]["file"]["kubeConfigPath"]) as f:
            discovery = json.load(f)
        cluster = discovery["clusters"][0]["cluster"]
        self.assertEqual(cluster["server"], "https://203.0.113.10:6443")
        self.assertEqual(kj.base64.b64decode(cluster["certificate-authority-data"]).decode(), CA)
        # kubeadm refuses a context whose user is missing; the user holds no credential.
        context = {c["name"]: c["context"] for c in discovery["contexts"]}[discovery["current-context"]]
        self.assertEqual(context["cluster"], discovery["clusters"][0]["name"])
        self.assertEqual(discovery["users"], [{"name": context["user"], "user": {}}])
        self.assertEqual(join["timeouts"]["discovery"], "1m0s")

    def test_a_failed_join_is_reset_and_tried_again(self):
        self.join([False, True])
        self.assertEqual([c[1] for c in self.commands], ["join", "reset", "join"])

    def test_it_gives_up_and_cleans_up(self):
        with self.assertRaises(kj.JoinError):
            self.join([False, False, False])
        self.assertEqual([c[1] for c in self.commands].count("join"), kj.JOIN_ATTEMPTS)
        self.assertFalse(os.path.exists(self.run_dir))
        self.assertFalse(os.path.lexists(self.bootstrap))

    def test_no_join_with_a_token_about_to_expire(self):
        with self.assertRaises(kj.JoinError):
            self.join([True], clock=lambda: NOW + timedelta(minutes=14, seconds=30))
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
