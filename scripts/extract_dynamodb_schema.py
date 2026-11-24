import json

from utils import get_dynamodb_schema

if __name__ == "__main__":
    print(json.dumps(get_dynamodb_schema(), indent=2))
