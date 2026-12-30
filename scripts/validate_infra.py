"""Offline template validation. AWS/cfn-lint validation remains a separate check."""

from utils import ROOT, get_dynamodb_schema, load_template


def validate():
    templates = {}
    for filename in ("cf.yml", "cf-code.yml", "cf-cert.yml"):
        template = load_template(ROOT / filename)
        if template.get("AWSTemplateFormatVersion") != "2010-09-09" or not template.get("Resources"):
            raise ValueError(f"Invalid template: {filename}")
        templates[filename] = template
        print(f"Parsed {filename}")
    template = templates["cf.yml"]
    required = {"Project", "DeploymentName", "Owner", "Stage", "Env", "DomainName", "HostedZoneId", "CertificateArn",
                "CodeBucketName", "ApiFuncS3Key", "WebFuncS3Key", "ParameterPrefix", "RuntimeConfigVersion", "GoogleCredentialsSecretArn",
                "SESSourceArn", "SESFromEmail"}
    for filename in ("cf.yml", "cf-cert.yml"):
        if not {"RedirectDomainName", "RedirectHostedZoneId"}.issubset(templates[filename]["Parameters"]):
            raise ValueError(f"Missing redirect deployment parameters in {filename}")
    if not required.issubset(template["Parameters"]):
        raise ValueError("Application template does not accept the deployment parameters")
    for filename, outputs in (
        ("cf.yml", {"ApiFunctionName", "WebFunctionName", "SiteURL", "SiteBucketName", "DistributionId", "DynamoDBTableName", "CognitoUserPoolId", "CognitoClientId"}),
        ("cf-cert.yml", {"CertificateArn"}),
        ("cf-code.yml", {"CodeBucketName"}),
    ):
        if not outputs.issubset(templates[filename].get("Outputs", {})):
            raise ValueError(f"Missing deployment outputs in {filename}")
    resources = template["Resources"]
    for target, route in (("Web", "ANY /api/home"), ("Api", "ANY /api/{proxy+}")):
        function = resources[target + "Function"]["Properties"]
        variables = function["Environment"]["Variables"]
        if variables.get("PROD_CONFIG_PREFIX") != "ParameterPrefix" or variables.get("AUTH_PROVIDER") != "cognito":
            raise ValueError("Lambda configuration must use the stack parameter prefix and Cognito")
        if variables.get("RUNTIME_CONFIG_VERSION") != "RuntimeConfigVersion":
            raise ValueError("Both Lambdas must restart after runtime settings change")
        routing = resources[target + "Route"]["Properties"]
        if (function["Code"]["S3Key"] != target + "FuncS3Key" or routing["RouteKey"] != route
                or routing["Target"] != "integrations/${" + target + "Integration}"
                or resources[target + "Integration"]["Properties"]["IntegrationUri"] != target + "Function.Arn"):
            raise ValueError(f"Invalid {target} Lambda routing or package")
    schema = get_dynamodb_schema()
    if schema["KeySchema"] != [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}]:
        raise ValueError("DynamoDB adapter requires pk/sk keys")
    print("Local DynamoDB schema matches cf.yml. This does not validate AWS provisioning or IAM")


if __name__ == "__main__":
    validate()
