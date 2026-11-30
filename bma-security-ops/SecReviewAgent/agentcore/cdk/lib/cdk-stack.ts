import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import { CfnOutput, Stack, type StackProps } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import { ScanResources } from './scan-resources';

export interface AgentCoreStackProps extends StackProps {
  /** Props for the AgentCore application, produced by transformAgentCoreJson from agentcore/agentcore.json. */
  application: AgentCoreApplicationProps;
}

/**
 * The stack the AgentCore CLI deploys. Everything declared in agentcore/agentcore.json is
 * created by the AgentCoreApplication construct. Add your own resources below it and wire
 * them to your runtimes and harnesses through the application's accessors.
 */
export class AgentCoreStack extends Stack {
  public readonly application: AgentCoreApplication;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);
    this.application = new AgentCoreApplication(this, 'Application', props.application);

    // Created only while the project declares a Bedrock Managed Agents runtime,
    // so `agentcore remove all` leaves an empty stack that the CLI can delete.
    const sessionRole = this.application.bmaSessionRole;
    if (sessionRole) {
      const githubRepo = process.env.GITHUB_REPO;
      if (!githubRepo) {
        throw new Error('Set GITHUB_REPO=owner/name: the repository whose pull requests may start scans.');
      }
      const scan = new ScanResources(this, 'Scan', {
        githubRepo,
        oidcProviderArn: process.env.GITHUB_OIDC_PROVIDER_ARN || undefined,
        oidcSubjectPrefix: process.env.GITHUB_OIDC_SUBJECT_PREFIX || undefined,
        sessionRole,
      });
      new CfnOutput(this, 'ScanBucketName', { value: scan.bucket.bucketName });
      new CfnOutput(this, 'InvokerRoleArn', { value: scan.invokerRole.roleArn });
    }
  }
}
