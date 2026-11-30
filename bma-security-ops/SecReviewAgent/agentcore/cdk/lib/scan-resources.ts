import { Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

const GITHUB_OIDC_HOST = 'token.actions.githubusercontent.com';
const REPOSITORY_NAME = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const SUBJECT_PREFIX = /^repo:[A-Za-z0-9_.-]+(@\d+)?\/[A-Za-z0-9_.-]+(@\d+)?$/;

export interface ScanResourcesProps {
  /** The GitHub repository whose pull requests may start a scan, as `owner/name`. */
  githubRepo: string;
  /** The repository's OIDC subject prefix (`sub_claim_prefix`), for example `repo:owner@<id>/name@<id>`. */
  oidcSubjectPrefix?: string;
  /** ARN of the account's existing GitHub OIDC provider. Omit to create one. */
  oidcProviderArn?: string;
  /** The role Bedrock Managed Agents assumes for a session. */
  sessionRole: iam.IRole;
}

/** The private bucket for a run's source and results, and the role GitHub Actions assumes through OIDC. */
export class ScanResources extends Construct {
  public readonly bucket: s3.Bucket;
  public readonly invokerRole: iam.Role;

  constructor(scope: Construct, id: string, props: ScanResourcesProps) {
    super(scope, id);
    if (!REPOSITORY_NAME.test(props.githubRepo)) {
      throw new Error(`githubRepo must be owner/name, got "${props.githubRepo}"`);
    }

    const subjectPrefix = props.oidcSubjectPrefix ?? `repo:${props.githubRepo}`;
    // The prefix may add IDs to the names, nothing else: same owner, same repository, no wildcards.
    if (!SUBJECT_PREFIX.test(subjectPrefix) || subjectPrefix.replace(/@\d+/g, '') !== `repo:${props.githubRepo}`) {
      throw new Error(`OIDC subject prefix "${subjectPrefix}" is not a subject prefix of ${props.githubRepo}`);
    }

    this.bucket = new s3.Bucket(this, 'Bucket', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      lifecycleRules: [{ prefix: 'runs/', expiration: Duration.days(1) }],
      // A demo stack: the bucket holds only short-lived run objects, so it goes with the stack.
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    const providerArn =
      props.oidcProviderArn ??
      new iam.OidcProviderNative(this, 'GitHubOidc', {
        url: `https://${GITHUB_OIDC_HOST}`,
        clientIds: ['sts.amazonaws.com'],
      }).oidcProviderArn;

    this.invokerRole = new iam.Role(this, 'InvokerRole', {
      description: `Starts security review scans for pull requests of ${props.githubRepo}`,
      maxSessionDuration: Duration.hours(1),
      assumedBy: new iam.FederatedPrincipal(
        providerArn,
        {
          StringEquals: {
            [`${GITHUB_OIDC_HOST}:aud`]: 'sts.amazonaws.com',
            [`${GITHUB_OIDC_HOST}:sub`]: `${subjectPrefix}:pull_request`,
          },
        },
        'sts:AssumeRoleWithWebIdentity'
      ),
    });

    const stack = Stack.of(this);
    this.invokerRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['s3:GetObject', 's3:PutObject'],
        resources: [this.bucket.arnForObjects('runs/*')],
      })
    );
    this.invokerRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['bedrock-mantle:CreateAgentSession', 'bedrock-mantle:DeleteAgentSession'],
        resources: [`arn:${stack.partition}:bedrock-mantle:${stack.region}:${stack.account}:*`],
      })
    );
    this.invokerRole.addToPolicy(
      new iam.PolicyStatement({
        // Exchanges the role's credentials for a short-lived bearer token; it has no resource type.
        actions: ['bedrock-mantle:CallWithBearerToken'],
        resources: ['*'],
      })
    );
    this.invokerRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['iam:PassRole'],
        resources: [props.sessionRole.roleArn],
        conditions: { StringEquals: { 'iam:PassedToService': 'bedrock-mantle.amazonaws.com' } },
      })
    );
  }
}
