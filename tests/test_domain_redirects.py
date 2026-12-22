"""Additional redirect domains use the same canonical URL for every request."""

import json
import subprocess
import unittest

from domain_redirects import redirect_template


class DomainRedirectTests(unittest.TestCase):
    def test_certificate_dns_and_distribution_agree(self):
        zones = {"first.example": "Z1", "second.example": "Z2"}
        resources = redirect_template("target.example", zones, "private", "us-west-2")["Resources"]
        cert = resources["Certificate"]["Properties"]
        distribution = resources["Distribution"]["Properties"]["DistributionConfig"]
        names = {host for domain in zones for host in (domain, "www." + domain)}
        self.assertEqual(set(distribution["Aliases"]), names)
        self.assertEqual({cert["DomainName"], *cert["SubjectAlternativeNames"]}, names)
        self.assertEqual({option["DomainName"]: option["HostedZoneId"] for option in cert["DomainValidationOptions"]},
                         {host: zones[host.removeprefix("www.")] for host in names})
        for domain, zone in zones.items():
            group = resources["Records" + zone]["Properties"]
            self.assertEqual(group["HostedZoneId"], zone)
            self.assertEqual({(entry["Name"], entry["Type"]) for entry in group["RecordSets"]},
                             {(host, kind) for host in (domain, "www." + domain) for kind in ("A", "AAAA")})
        behavior = distribution["DefaultCacheBehavior"]
        self.assertEqual(behavior["ViewerProtocolPolicy"], "redirect-to-https")
        self.assertEqual(behavior["FunctionAssociations"][0]["EventType"], "viewer-request")

    def test_permanent_redirect_keeps_path_and_values(self):
        resources = redirect_template("target.example", {"other.example": "Z1"}, "private", "us-west-2")["Resources"]
        source = resources["Redirect"]["Properties"]["FunctionCode"]
        cases = [
            ("/", {}, "/"),
            ("//outside.example/path", {}, "//outside.example/path"),
            ("/api/health", {"a": {"multiValue": [{"value": "1"}, {"value": "2"}]},
                            "q": {"value": "a%20b%26c"}}, "/api/health?a=1&a=2&q=a%20b%26c"),
        ]
        for path, query, expected in cases:
            event = {"request": {"uri": path, "querystring": query}}
            result = subprocess.run(["node", "-"], input=source + "\nconsole.log(JSON.stringify(handler(" +
                                    json.dumps(event) + ")))", capture_output=True, text=True, check=True)
            response = json.loads(result.stdout)
            self.assertEqual(response["statusCode"], 308)
            self.assertEqual(response["headers"]["location"]["value"], "https://target.example" + expected)

    def test_refuse_loops_ambiguous_zones_and_invalid_targets(self):
        for target, zones in (("a.example", {"a.example": "Z1"}), ("www.a.example", {"a.example": "Z1"}),
                              ("target.example", {"a.example": "Z1", "b.example": "Z1"}),
                              ("bad.example/path", {"a.example": "Z1"}), ("target.example", {})):
            with self.assertRaises(ValueError):
                redirect_template(target, zones, "private", "us-west-2")
