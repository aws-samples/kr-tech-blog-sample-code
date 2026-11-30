import { App, Stack } from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import * as iam from 'aws-cdk-lib/aws-iam';
import { ScanResources } from '../lib/scan-resources';

const EXISTING_PROVIDER = 'arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com';

function synth(props: { githubRepo?: string; oidcProviderArn?: string; oidcSubjectPrefix?: string } = {}): Template {
  const stack = new Stack(new App(), 'Test', { env: { account: '111122223333', region: 'us-east-1' } });
  const sessionRole = new iam.Role(stack, 'SessionRole', {
    assumedBy: new iam.ServicePrincipal('bedrock-mantle.amazonaws.com'),
  });
  new ScanResources(stack, 'Scan', {
    githubRepo: props.githubRepo ?? 'octo/demo',
    oidcProviderArn: props.oidcProviderArn,
    oidcSubjectPrefix: props.oidcSubjectPrefix,
    sessionRole,
  });
  return Template.fromStack(stack);
}

/** Every statement of the invoker role's policies, flattened. */
function invokerStatements(template: Template): any[] {
  const policies = template.findResources('AWS::IAM::Policy', {
    Properties: { Roles: [{ Ref: Match.stringLikeRegexp('ScanInvokerRole') }] },
  });
  return Object.values(policies).flatMap((policy: any) => policy.Properties.PolicyDocument.Statement);
}

function actionsOf(statement: any): string[] {
  return ([] as string[]).concat(statement.Action);
}

test('bucket is private, encrypted, and expires run objects after a day', () => {
  synth().hasResourceProperties('AWS::S3::Bucket', {
    PublicAccessBlockConfiguration: {
      BlockPublicAcls: true,
      BlockPublicPolicy: true,
      IgnorePublicAcls: true,
      RestrictPublicBuckets: true,
    },
    BucketEncryption: Match.objectLike({}),
    LifecycleConfiguration: {
      Rules: Match.arrayWith([Match.objectLike({ Prefix: 'runs/', ExpirationInDays: 1, Status: 'Enabled' })]),
    },
  });
});

test('bucket refuses requests that do not use TLS', () => {
  synth().hasResourceProperties('AWS::S3::BucketPolicy', {
    PolicyDocument: {
      Statement: Match.arrayWith([
        Match.objectLike({ Effect: 'Deny', Condition: { Bool: { 'aws:SecureTransport': 'false' } } }),
      ]),
    },
  });
});

test('invoker role trusts only pull_request runs of the given repository', () => {
  synth({ githubRepo: 'octo/demo' }).hasResourceProperties('AWS::IAM::Role', {
    AssumeRolePolicyDocument: {
      Statement: [
        Match.objectLike({
          Action: 'sts:AssumeRoleWithWebIdentity',
          Condition: {
            StringEquals: {
              'token.actions.githubusercontent.com:aud': 'sts.amazonaws.com',
              'token.actions.githubusercontent.com:sub': 'repo:octo/demo:pull_request',
            },
          },
        }),
      ],
    },
  });
});

test('invoker role reaches S3 only under runs/ and only to get and put objects', () => {
  const s3Statements = invokerStatements(synth()).filter(statement =>
    actionsOf(statement).some(action => action.startsWith('s3:'))
  );

  expect(s3Statements).toHaveLength(1);
  expect(actionsOf(s3Statements[0]).sort()).toEqual(['s3:GetObject', 's3:PutObject']);
  expect(JSON.stringify(s3Statements[0].Resource)).toContain('/runs/*');
});

test('invoker role may pass only the session role, and only to Bedrock Managed Agents', () => {
  const passRole = invokerStatements(synth()).filter(statement => actionsOf(statement).includes('iam:PassRole'));

  expect(passRole).toHaveLength(1);
  expect(passRole[0].Resource).toEqual({ 'Fn::GetAtt': [expect.stringMatching(/SessionRole/), 'Arn'] });
  expect(passRole[0].Condition).toEqual({ StringEquals: { 'iam:PassedToService': 'bedrock-mantle.amazonaws.com' } });
});

test('invoker role can run sessions but cannot change IAM or other AWS services', () => {
  const actions = invokerStatements(synth()).flatMap(actionsOf);

  expect(actions).toEqual(
    expect.arrayContaining([
      'bedrock-mantle:CreateAgentSession',
      'bedrock-mantle:DeleteAgentSession',
      'bedrock-mantle:CallWithBearerToken',
    ])
  );
  // Exactly what the invoker calls: start a session, delete it, and sign the requests.
  expect(actions.filter(action => action.startsWith('bedrock-mantle:')).sort()).toEqual([
    'bedrock-mantle:CallWithBearerToken',
    'bedrock-mantle:CreateAgentSession',
    'bedrock-mantle:DeleteAgentSession',
  ]);
  const services = new Set(actions.map(action => action.split(':')[0]));
  expect([...services].sort()).toEqual(['bedrock-mantle', 'iam', 's3']);
  expect(actions.filter(action => action.startsWith('iam:'))).toEqual(['iam:PassRole']);
  expect(actions.some(action => action.includes('*'))).toBe(false);
});

test('creates the GitHub OIDC provider when none is given', () => {
  synth().resourceCountIs('AWS::IAM::OIDCProvider', 1);
});

test('an existing GitHub OIDC provider is used instead of creating one', () => {
  const template = synth({ oidcProviderArn: EXISTING_PROVIDER });

  template.resourceCountIs('AWS::IAM::OIDCProvider', 0);
  template.hasResourceProperties('AWS::IAM::Role', {
    AssumeRolePolicyDocument: {
      Statement: [Match.objectLike({ Principal: { Federated: EXISTING_PROVIDER } })],
    },
  });
});

test.each(['octo', 'octo/*', '*/demo', 'octo/demo:ref', ''])('rejects the repository name %p', name => {
  expect(() => synth({ githubRepo: name || ' ' })).toThrow(/owner\/name/);
});

function trustedSubject(template: Template): string {
  const roles = template.findResources('AWS::IAM::Role', {
    Properties: { AssumeRolePolicyDocument: { Statement: [Match.objectLike({ Action: 'sts:AssumeRoleWithWebIdentity' })] } },
  });
  const [role]: any[] = Object.values(roles);
  return role.Properties.AssumeRolePolicyDocument.Statement[0].Condition.StringEquals['token.actions.githubusercontent.com:sub'];
}

test('a repository with immutable OIDC subjects is trusted by its ID-bearing subject', () => {
  const template = synth({ githubRepo: 'octo/demo', oidcSubjectPrefix: 'repo:octo@189809365/demo@1471518093' });

  expect(trustedSubject(template)).toBe('repo:octo@189809365/demo@1471518093:pull_request');
});

test('without a subject prefix the classic name-only subject is trusted', () => {
  expect(trustedSubject(synth({ githubRepo: 'octo/demo' }))).toBe('repo:octo/demo:pull_request');
});

test.each([
  'repo:other@1/demo@2', // a different owner
  'repo:octo@1/other@2', // a different repository
  'repo:octo@*/demo@*', // wildcards
  'repo:octo@1/demo@2:ref:refs/heads/main', // more than the prefix
  'octo@1/demo@2', // not a repo subject
])('rejects the subject prefix %p for octo/demo', prefix => {
  expect(() => synth({ githubRepo: 'octo/demo', oidcSubjectPrefix: prefix })).toThrow(/subject prefix/);
});
