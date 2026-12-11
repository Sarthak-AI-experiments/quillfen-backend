import os
from functools import lru_cache

import boto3


@lru_cache
def get_openai_api_key() -> str:
    env = os.getenv("OPENAI_API_KEY")
    if env:
        return env
    client = boto3.client("secretsmanager", region_name="us-west-2")
    return client.get_secret_value(SecretId="openai/api-key")["SecretString"]
