# Secure Static Website on AWS

A static website deployed to a **private Amazon S3 bucket**, delivered globally by CloudFront, protected by AWS WAF, and exposed through Route 53 with an ACM-managed HTTPS certificate. Infrastructure is provisioned with native CloudFormation; GitHub Actions deploys on pushes to `main` using GitHub OIDC.

## Architecture

```mermaid
flowchart LR
    U[Visitors / Browsers] -->|HTTPS DNS lookup| R53[Route 53<br/>A + AAAA aliases]
    R53 --> WAF[AWS WAF v2<br/>Managed rule groups]
    WAF --> CF[CloudFront CDN<br/>CachingOptimized<br/>redirect-to-https]
    CF --> FN[CloudFront Function<br/>clean directory index routing]
    FN -->|Cache miss: SigV4 OAC| S3[(Private S3 bucket<br/>Block Public Access: all true)]
    ACM[ACM certificate<br/>us-east-1] -.->|DNS validation| R53
    GH[GitHub Actions<br/>OIDC role] -->|CloudFormation deploy + S3 sync + invalidation| CF
    GH -->|Upload website files| S3
    style S3 fill:#e8f5e9,stroke:#2e7d32,color:#102a16
    style WAF fill:#fff3e0,stroke:#ef6c00,color:#3e2723
```

**Request path:** Browser → Route 53 → CloudFront (WAF is associated with the distribution and evaluates viewer requests) → CloudFront Function → cache → OAC/SigV4 → private S3 origin. ACM validates the apex and `www` names through Route 53 DNS records. GitHub Actions is a deployment plane, not part of the public request path.

The CloudFront Function is associated with the viewer-request event and rewrites `/docs/` to `/docs/index.html` and `/docs` to `/docs/index.html`. The default root object handles `/`.

### Render a PNG locally

```bash
python3 -m pip install diagrams
# Install Graphviz too: https://graphviz.org/download/
python3 docs/generate_diagram.py
```

This writes `docs/aws-static-site-architecture.png`.

## Repository layout

```text
.
├── .github/workflows/deploy.yml
├── cloudformation/template.yaml
├── docs/generate_diagram.py
├── website/
│   ├── index.html
│   ├── style.css
│   ├── script.js
│   └── error.html
├── .gitignore
└── README.md
```

## Prerequisites

- AWS account and AWS CLI v2 configured for an identity allowed to deploy the stack.
- A **public Route 53 hosted zone** for the root domain. The domain's registrar must delegate to that hosted zone's name servers.
- A domain such as `example.com`; the stack provisions `example.com` and `www.example.com`.
- GitHub repository and permission to configure Actions variables.
- Deploy the stack in **`us-east-1`**. CloudFront ACM certificates and WAF ACLs with `Scope: CLOUDFRONT` must be in this region.

The template creates the certificate, DNS validation records, WAF ACL, CloudFront distribution, private bucket, bucket policy and Route 53 aliases. CloudFront distribution creation and certificate validation can take several minutes.

## 1. Configure variables

Replace the example values below:

```bash
export AWS_REGION=us-east-1
export DOMAIN_NAME=example.com
export HOSTED_ZONE_ID=Z0123456789EXAMPLE
export PROJECT_NAME=northstar-site
export STACK_NAME=northstar-static-site
```

`HOSTED_ZONE_ID` is the hosted zone ID only, without `/hostedzone/`. `PROJECT_NAME` must be 3–30 lowercase letters, numbers or hyphens. The bucket name is generated as `<project>-<account>-<region>-site` and must not already exist.

## 2. Validate and deploy CloudFormation

```bash
aws cloudformation validate-template \
  --region "$AWS_REGION" \
  --template-body file://cloudformation/template.yaml

aws cloudformation deploy \
  --region "$AWS_REGION" \
  --stack-name "$STACK_NAME" \
  --template-file cloudformation/template.yaml \
  --parameter-overrides \
    DomainName="$DOMAIN_NAME" \
    HostedZoneId="$HOSTED_ZONE_ID" \
    ProjectName="$PROJECT_NAME"
```

No IAM resources are created by this template, so `CAPABILITY_IAM` is not required. The deployment identity must have permissions for CloudFormation stack/change-set operations and the underlying ACM, Route 53, S3, CloudFront, CloudFront Function and WAFv2 resource operations. For a tightly controlled production setup, use a dedicated CloudFormation service execution role and grant the GitHub role only change-set/stack operations plus `iam:PassRole` for that exact execution role.

Wait for completion and read outputs:

```bash
aws cloudformation wait stack-create-complete --region "$AWS_REGION" --stack-name "$STACK_NAME"
aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name "$STACK_NAME" \
  --query 'Stacks[0].Outputs' --output table

BUCKET=$(aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name "$STACK_NAME" \
  --query "Stacks[0].Outputs[?OutputKey=='WebsiteBucketName'].OutputValue | [0]" --output text)
DIST_ID=$(aws cloudformation describe-stacks --region "$AWS_REGION" --stack-name "$STACK_NAME" \
  --query "Stacks[0].Outputs[?OutputKey=='CloudFrontDistributionId'].OutputValue | [0]" --output text)
```

For a later update, `aws cloudformation deploy` updates the existing stack. Use `aws cloudformation wait stack-update-complete` after an update, not the create waiter.

## 3. Upload website assets and invalidate CloudFront

```bash
aws s3 sync ./website/ "s3://${BUCKET}/" --delete --region "$AWS_REGION"
aws cloudfront create-invalidation --distribution-id "$DIST_ID" --paths '/*'
```

The bucket is private: the sync operation uses your AWS deployment identity; website visitors do not access S3 directly. Do not enable S3 static website hosting or public ACLs/policies.

## 4. Verify the deployment

```bash
# HTTPS should return a successful response.
curl -sS -o /dev/null -w '%{http_code}\n' "https://${DOMAIN_NAME}/"

# HTTP should redirect to HTTPS (typically 301 or 307).
curl -sSI "http://${DOMAIN_NAME}/"

# Directory routing should serve an index document (create website/docs/index.html to test).
curl -sSI "https://${DOMAIN_NAME}/docs/"
curl -sSI "https://${DOMAIN_NAME}/docs"

# Missing paths should return the custom error document with HTTP 404.
curl -sSI "https://${DOMAIN_NAME}/does-not-exist"

# A direct request to the S3 REST endpoint must be denied.
aws s3api get-bucket-location --bucket "$BUCKET" --region "$AWS_REGION"
S3_REGION=$(aws s3api get-bucket-location --bucket "$BUCKET" --region "$AWS_REGION" --query 'LocationConstraint' --output text)
[ "$S3_REGION" = "None" ] && S3_REGION=us-east-1
curl -sSI "https://${BUCKET}.s3.${S3_REGION}.amazonaws.com/index.html"
```

The direct S3 object request should return `403 AccessDenied` (assuming the object exists). `get-bucket-location` is an authenticated administrative check and is not a public access test.

### WAF test

A test string is not proof that a particular managed rule matched. The following probes are useful smoke tests; depending on managed-rule version and inspection component, a probe can be allowed. Confirm the result in the WAF sampled requests / CloudWatch metrics before treating the test as passed.

```bash
curl -sS -D - -o /dev/null --get \
  --data-urlencode 'q=<script>alert(1)</script>' \
  "https://${DOMAIN_NAME}/"

curl -sS -D - -o /dev/null --get \
  --data-urlencode "q=' OR '1'='1" \
  "https://${DOMAIN_NAME}/"
```

Expected outcome for a matching blocking rule is `403`. This template includes CommonRuleSet, KnownBadInputsRuleSet, AmazonIpReputationList, and SQLiRuleSet. The additional SQLi group is intentional because the three originally requested groups do not guarantee SQL injection signature coverage. Do not repeatedly probe from a shared corporate/NAT IP in production. For controlled validation, use a staging distribution and inspect the WAF sampled request details.

## 5. GitHub Actions OIDC setup

Create an IAM OIDC identity provider for `https://token.actions.githubusercontent.com` if one does not already exist. Configure the provider audience as `sts.amazonaws.com`. Create an IAM role trusted only by your repository and `main` branch. Example trust policy (replace owner and repository):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:YOUR_GITHUB_OWNER/YOUR_REPOSITORY:ref:refs/heads/main"
      }
    }
  }]
}
```

Attach a permissions policy to the role. Scope the CloudFormation actions to this stack ARN and scope resource actions to the bucket, distribution, hosted zone, certificate and WAF resources where the relevant IAM action supports resource-level permissions. Some CloudFormation create/list and CloudFront/WAF actions require `Resource: "*"`; document those exceptions and review the policy against the exact operations used. Prefer a dedicated CloudFormation service role for the underlying resource permissions; allow the GitHub role to pass only that role (`iam:PassRole` with an `iam:PassedToService` condition for `cloudformation.amazonaws.com`).

In GitHub repository **Settings → Secrets and variables → Actions → Variables**, add:

| Variable | Value |
|---|---|
| `AWS_ROLE_TO_ASSUME` | IAM role ARN for GitHub OIDC |
| `AWS_REGION` | `us-east-1` |
| `DOMAIN_NAME` | Root domain, e.g. `example.com` |
| `HOSTED_ZONE_ID` | Route 53 public hosted zone ID |
| `PROJECT_NAME` | 3–30 character project slug |
| `STACK_NAME` | CloudFormation stack name |

The workflow runs on pushes to `main`, deploys/updates CloudFormation, syncs the website, and invalidates `/*`. It also supports manual `workflow_dispatch` runs. Protect `main` with required reviews and status checks before enabling production deployment.

## 6. Initialize and push to GitHub

Create an empty GitHub repository first (do not initialize it with a README, license or `.gitignore`), then run:

```bash
cd aws-secure-static-site
git init -b main
git add .
git commit -m "feat: add secure AWS static website platform"
git remote add origin https://github.com/YOUR_GITHUB_OWNER/YOUR_REPOSITORY.git
git push -u origin main
```

Subsequent changes:

```bash
git add .
git commit -m "chore: update static website"
git push origin main
```

## Security and operational notes

- S3 Block Public Access is enabled at all four levels; ownership is `BucketOwnerEnforced`; bucket encryption is enabled; versioning is enabled; noncurrent object versions expire after 30 days.
- The bucket policy grants only `s3:GetObject` to the CloudFront service principal and constrains it to this distribution's `AWS:SourceArn`. No `ListBucket`, public principal, ACL, OAI or S3 website endpoint is used.
- CloudFront uses the AWS-managed `CachingOptimized` policy, compression, IPv6, HTTP/2+3, HTTPS redirect and TLS 1.2 2021 minimum.
- WAF is associated directly with CloudFront. Managed rule groups can have false positives; evaluate sampled requests and consider count-mode overrides during a staged rollout before switching to block.
- CloudFront custom error responses map origin 403/404 to `/error.html` and return HTTP 404. A missing object can initially surface as S3 403 because the private bucket does not reveal object existence.
- The stack is intentionally single-region (`us-east-1`) because of CloudFront ACM/WAF requirements. S3 is also created in that region by this template.
- For production, consider WAF logging to a protected destination, CloudTrail, CloudFront standard/real-time logs, alarms, budget alerts, a documented rollback process, and a separate staging environment.
