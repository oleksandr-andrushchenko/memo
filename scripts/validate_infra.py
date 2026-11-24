"""Offline template validation. AWS/cfn-lint validation remains a separate check."""

from utils import ROOT, get_dynamodb_schema, load_template


def validate():
    for filename in ("cf.yml", "cf-code.yml", "cf-cert.yml"):
        template = load_template(ROOT / filename)
        if template.get("AWSTemplateFormatVersion") != "2010-09-09" or not template.get("Resources"):
            raise ValueError(f"Invalid template: {filename}")
        print(f"Parsed {filename}")
    schema = get_dynamodb_schema()
    if schema["KeySchema"] != [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}]:
        raise ValueError("DynamoDB adapter requires pk/sk keys")
    print("Local DynamoDB schema matches cf.yml. This does not validate AWS provisioning or IAM.")


if __name__ == "__main__":
    validate()
