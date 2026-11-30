import { App } from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { transformAgentCoreJson } from '@aws/agentcore-cdk';
import { AgentCoreStack } from '../lib/cdk-stack';

/** The project as `agentcore remove all` leaves it: nothing declared. */
const EMPTY_PROJECT = { name: 'SecReviewAgent', version: 2, managedBy: 'CDK', runtimes: [] };

function synthEmptyProject(): Template {
  const application = transformAgentCoreJson(EMPTY_PROJECT, {
    projectRoot: __dirname,
    credentials: {},
    target: { name: 'default', account: '111122223333', region: 'us-east-1' },
  } as any);
  const stack = new AgentCoreStack(new App(), 'Teardown', {
    env: { account: '111122223333', region: 'us-east-1' },
    application,
  });
  return Template.fromStack(stack);
}

describe('a project with nothing declared', () => {
  const saved = process.env.GITHUB_REPO;
  afterEach(() => {
    if (saved === undefined) delete process.env.GITHUB_REPO;
    else process.env.GITHUB_REPO = saved;
  });

  test('synthesizes without GITHUB_REPO, so the CLI can remove the stack', () => {
    delete process.env.GITHUB_REPO;

    expect(() => synthEmptyProject()).not.toThrow();
  });

  test('leaves no scan bucket or invoker role behind', () => {
    process.env.GITHUB_REPO = 'octo/demo';

    const template = synthEmptyProject();

    template.resourceCountIs('AWS::S3::Bucket', 0);
    template.resourceCountIs('AWS::IAM::Role', 0);
    expect(Object.keys(template.toJSON().Outputs ?? {})).toEqual([]);
    expect(Object.keys(template.toJSON().Resources ?? {})).toEqual([]);
  });
});
