"""Read the site's redirect list and build its optional CloudFront stack."""

import json
import re
import tempfile
from pathlib import Path

from production_config import aws_json


def read_domains(path, target):
    data = json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError("Expected a site settings object")
    canonical = data.get("domain_name", "")
    if canonical not in ("", target):
        raise ValueError("Site domain_name must match the deployment DOMAIN_NAME")
    domains = data.get("redirect_domains", [])
    migration = data.get("migration_domain", "")
    if not isinstance(domains, list) or not isinstance(migration, str):
        raise ValueError("Expected redirect_domains to be a list and migration_domain to be a hostname")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    for name in [target, *domains]:
        if (not isinstance(name, str) or len(name) > 249 or name.startswith("www.")
                or not re.fullmatch(rf"{label}(?:\.{label})+", name)):
            raise ValueError("Use lowercase domain names without protocols, www or paths")
    if target in domains or len(set(domains)) != len(domains):
        raise ValueError("Redirect domains must be unique and exclude the destination")
    # Preserve existing stack ownership without assigning special meaning to list order.
    primary = migration if migration in domains else ""
    additional = sorted(name for name in domains if name != primary)
    if len(additional) > 5:
        raise ValueError("The additional certificate supports up to five apex and www pairs")
    return primary, additional


def public_zone(settings, name):
    result = aws_json(settings, "route53", "list-hosted-zones-by-name", "--dns-name", name, "--max-items", "10")
    public = [zone for zone in result["HostedZones"] if zone["Name"] == name + "." and not zone["Config"]["PrivateZone"]]
    if len(public) != 1:
        raise ValueError("Expected exactly one matching public zone for " + name)
    return public[0]["Id"].split("/")[-1]


def redirect_template(target, zones, bucket, region):
    hosts = {host: zone for domain, zone in sorted(zones.items()) for host in (domain, "www." + domain)}
    if len(set(zones.values())) != len(zones) or not 1 <= len(zones) <= 5 or len(hosts) != 2 * len(zones) or target in hosts:
        raise ValueError("Provide one to five distinct domains separate from the canonical site")
    if any(not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) for host in [target, *hosts]):
        raise ValueError("Invalid hostname")
    code = """function handler(event) {
    var request = event.request;
    var pairs = [];
    Object.keys(request.querystring).forEach(function (key) {
        var entry = request.querystring[key];
        (entry.multiValue || [entry]).forEach(function (item) {
            pairs.push(key + '=' + item.value);
        });
    });
    var url = 'https://TARGET' + request.uri + (pairs.length ? '?' + pairs.join('&') : '');
    return {statusCode: 308, headers: {location: {value: url}, 'cache-control': {value: 'no-store'}}};
}""".replace("TARGET", target)
    resources = {
        "Certificate": {"Type": "AWS::CertificateManager::Certificate", "Properties": {
            "DomainName": next(iter(hosts)), "SubjectAlternativeNames": list(hosts)[1:],
            "ValidationMethod": "DNS",
            "DomainValidationOptions": [{"DomainName": host, "HostedZoneId": zone} for host, zone in hosts.items()],
        }},
        "Redirect": {"Type": "AWS::CloudFront::Function", "Properties": {
            "Name": {"Fn::Sub": "${AWS::StackName}-canonical"}, "AutoPublish": True,
            "FunctionConfig": {"Runtime": "cloudfront-js-2.0", "Comment": "Redirect to " + target},
            "FunctionCode": code,
        }},
        "Distribution": {"Type": "AWS::CloudFront::Distribution", "Properties": {"DistributionConfig": {
            "Enabled": True, "IPV6Enabled": True, "Aliases": list(hosts),
            "ViewerCertificate": {"AcmCertificateArn": {"Ref": "Certificate"},
                                  "SslSupportMethod": "sni-only", "MinimumProtocolVersion": "TLSv1.2_2021"},
            # Viewer requests always return a redirect. Grant no origin access to this distribution.
            "Origins": [{"Id": "private", "DomainName": f"{bucket}.s3.{region}.amazonaws.com",
                         "S3OriginConfig": {"OriginAccessIdentity": ""}}],
            "DefaultCacheBehavior": {
                "TargetOriginId": "private", "ViewerProtocolPolicy": "redirect-to-https",
                "AllowedMethods": ["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "POST", "DELETE"],
                "CachePolicyId": "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",
                "FunctionAssociations": [{"EventType": "viewer-request",
                                          "FunctionARN": {"Fn::GetAtt": ["Redirect", "FunctionARN"]}}],
            },
        }}},
    }
    for domain, zone in zones.items():
        resources["Records" + zone] = {"Type": "AWS::Route53::RecordSetGroup", "Properties": {
            "HostedZoneId": zone, "RecordSets": [
                {"Name": host, "Type": kind, "AliasTarget": {"HostedZoneId": "Z2FDTNDATAQYW2",
                 "DNSName": {"Fn::GetAtt": ["Distribution", "DomainName"]}}}
                for host in (domain, "www." + domain) for kind in ("A", "AAAA")
            ],
        }}
    return {"AWSTemplateFormatVersion": "2010-09-09", "Resources": resources,
            "Parameters": {key: {"Type": "String"} for key in ("Project", "Owner", "Stage")}}


def deploy_redirects(deployment, zones):
    if not zones:
        return
    bucket = deployment.output(deployment.stack, "SiteBucketName")
    settings = deployment.settings
    template = redirect_template(settings["DOMAIN_NAME"], zones, bucket, settings["AWS_REGION"])
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "redirects.json"
        path.write_text(json.dumps(template))
        deployment.deploy(path, deployment.stack + "-redirects", region="us-east-1")
