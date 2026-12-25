"""Cognito pre-sign-up trigger for pools with Google sign-in."""

import json


def check_signup(event, client):
    source = event["triggerSource"]
    if source not in ("PreSignUp_SignUp", "PreSignUp_ExternalProvider"):
        return
    pool = event["userPoolId"]
    incoming = event["request"]["userAttributes"]
    email = incoming["email"].strip().lower()
    if not email:
        raise ValueError("Missing email")
    matches = client.list_users(UserPoolId=pool, Filter="email = " + json.dumps(email), Limit=2)
    users = matches["Users"]
    if matches.get("PaginationToken") or len(users) > 1:
        raise ValueError("Ambiguous account")
    if source == "PreSignUp_SignUp":
        # A password registration cannot demonstrate ownership of a Google account.
        if users:
            raise ValueError("Existing account")
        return

    provider, _, subject = event["userName"].partition("_")
    if provider.lower() != "google" or not subject or incoming.get("email_verified") != "true":
        raise ValueError("Unverified provider")
    # This pool uses email as the native username. ListUsers can lag behind sign-up.
    try:
        user = client.admin_get_user(UserPoolId=pool, Username=email)
    except client.exceptions.UserNotFoundException:
        if users:
            raise ValueError("Conflicting account") from None
        return

    attributes = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
    # Google can verify third-party addresses without retaining control of the mailbox.
    # The pool does not map a Workspace hosted-domain claim.
    if (not email.endswith("@gmail.com") or not user["Enabled"] or user["UserStatus"] != "CONFIRMED"
            or attributes.get("email_verified") != "true" or attributes["email"].lower() != email
            or attributes.get("identities") or (users and users[0]["Username"] != user["Username"])):
        raise ValueError("Cannot link account")
    client.admin_link_provider_for_user(
        UserPoolId=pool,
        DestinationUser={"ProviderName": "Cognito", "ProviderAttributeValue": user["Username"]},
        SourceUser={"ProviderName": "Google", "ProviderAttributeName": "Cognito_Subject",
                    "ProviderAttributeValue": subject},
    )


def handler(event, context):
    import boto3
    try:
        check_signup(event, boto3.client("cognito-idp"))
    except Exception as error:
        # Lambda errors are logged and can also reach the sign-in redirect.
        print("Sign-up rejected", type(error).__name__)
        raise ValueError("Unable to register. Try your original sign-in method") from None
    return event
