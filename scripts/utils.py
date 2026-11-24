"""CloudFormation schema is the source of truth for DynamoDB Local."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


class CloudFormationLoader(yaml.SafeLoader):
    pass


def cloudformation_tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    raise ValueError("Use long-form CloudFormation intrinsics for sequences and mappings")


CloudFormationLoader.add_multi_constructor("!", cloudformation_tag)


def load_template(path):
    return yaml.load(Path(path).read_text(), Loader=CloudFormationLoader)


def get_dynamodb_schema():
    properties = load_template(ROOT / "cf.yml")["Resources"]["DynamoDBTable"]["Properties"]
    allowed = {"BillingMode", "AttributeDefinitions", "KeySchema", "GlobalSecondaryIndexes"}
    return {key: value for key, value in properties.items() if key in allowed}
