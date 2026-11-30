# Amazon Bedrock Managed Agents와 Codex Security로 Pull Request 보안 리뷰 자동화하기

AWS 기술 블로그 글의 샘플 코드입니다. Pull Request(PR)를 열면 Codex Security가 변경분을 검토하고 결과를 PR 코멘트와 체크로 남깁니다. 스캔과 모델 추론은 AWS 계정의 Amazon Bedrock Managed Agents(BMA) 세션에서 실행됩니다.

> Amazon Bedrock Managed Agents는 프리뷰이며 동작과 API가 바뀔 수 있습니다.

## 구성

| 경로 | 내용 |
|---|---|
| `SecReviewAgent/` | AgentCore CLI 프로젝트. Runtime 이미지(`app/agent/`)와 CDK 스택(`agentcore/cdk/`) |
| `invoker/` | 러너에서 실행하는 호출기 `secreview` |
| `.github/workflows/security-review.yml` | PR 워크플로 |
| `runners/` | (선택) self-hosted 러너용 Amazon EKS 클러스터와 러너 정의 |
| `sample-app/` | 시연용 Flask 앱 |
| `demo/` | 시연용 변경 두 개. `vulnerable-change.patch`는 취약점을 일부러 넣은 변경 |

## 사전 준비

- BMA 프리뷰 리전(`us-east-1`, `us-east-2`, `us-west-2`)의 AWS 계정
- Amazon Bedrock의 OpenAI 모델 접근(`openai.gpt-6-astra` 또는 `openai.gpt-5.6-sol`)
- 배포 권한이 있는 AWS 자격증명과 AWS CDK 부트스트랩을 마친 계정
- Node.js 20.12 이상, [uv](https://docs.astral.sh/uv/), AWS CLI, GitHub CLI(`gh`)
- AgentCore CLI

```bash
npm install -g @aws/agentcore
```

## 1. 내 저장소로 옮기기

워크플로는 저장소 루트의 `.github/workflows/`에 있어야 실행됩니다. 이 디렉터리의 내용을 새 저장소의 루트로 복사합니다.

```bash
git clone https://github.com/aws-samples/kr-tech-blog-sample-code.git
cp -R kr-tech-blog-sample-code/bma-security-ops my-security-review
cd my-security-review
git init -b main
git add -A
git commit -m "Initial commit"
git remote add origin https://github.com/<owner>/<name>.git
git push -u origin main
```

## 2. 배포

리전과 저장소를 환경 변수로 지정합니다. 이후 명령은 이 값을 사용합니다.

```bash
export AWS_REGION=us-east-1
export GITHUB_REPO=<owner>/<name>
```

배포하기 전에 저장소의 OIDC 주체 접두사와 계정의 GitHub OIDC 공급자를 확인합니다.

```bash
gh api "repos/$GITHUB_REPO/actions/oidc/customization/sub" --jq .sub_claim_prefix
aws iam list-open-id-connect-providers --query "OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')].Arn" --output text
```

접두사에 `@`가 있으면 `GITHUB_OIDC_SUBJECT_PREFIX`를, 공급자가 이미 있으면 `GITHUB_OIDC_PROVIDER_ARN`을 지정합니다. 해당하지 않는 변수는 생략합니다.

```bash
export GITHUB_OIDC_SUBJECT_PREFIX='repo:<owner>@<id>/<name>@<id>'
export GITHUB_OIDC_PROVIDER_ARN=<provider-arn>
```

`agentcore deploy`는 계정 전체 설정인 Amazon CloudWatch Transaction Search를 켭니다. 그대로 두려면 배포 전에 `~/.agentcore/config.json`에 `"transactionSearch": false`를 넣습니다.

```bash
cd SecReviewAgent
agentcore deploy --region "$AWS_REGION"
```

첫 배포는 이미지 빌드를 포함해 10분쯤 걸립니다. AgentCore Runtime, IAM 역할, S3 버킷이 만들어집니다.

## 3. 저장소 변수

GitHub 저장소의 Settings, Secrets and variables, Actions, Variables 탭에 등록합니다.

| 변수 | 값 |
|---|---|
| `AWS_REGION` | 배포한 리전 |
| `AWS_ROLE_ARN` | 스택 출력 `InvokerRoleArn` |
| `SCAN_BUCKET` | 스택 출력 `ScanBucketName` |
| `BMA_RUNTIME_ARN` | `agentcore status --json`의 Runtime ARN |
| `BMA_SESSION_ROLE_ARN` | `agentcore/.cli/deployed-state.json`의 `bmaSession.roleArn` |
| `BMA_MODEL_ID` | `openai.gpt-6-astra` |
| `FAIL_ON_SEVERITY` | (선택) 체크를 실패시킬 최소 심각도. 기본 `high` |
| `UPLOAD_SARIF` | (선택) 기본 `true`. GitHub Code Security를 쓰지 않는 비공개 저장소는 `false` |
| `SCAN_RETRIES` | (선택) 자동 재시도 횟수. 기본 `0` |
| `RUNNER_LABELS` | (선택) self-hosted 러너를 쓰려면 `["self-hosted","linux"]` |

스택 출력은 다음 명령으로 확인합니다.

```bash
aws cloudformation describe-stacks --stack-name AgentCore-SecReviewAgent-default --region "$AWS_REGION" --query 'Stacks[0].Outputs'
```

## 4. 시연

`main` 브랜치 보호에서 `Codex Security (BMA)` 체크를 필수로 지정한 뒤 PR 두 개를 엽니다.

```bash
git checkout -b demo/vulnerable-change main
git apply demo/vulnerable-change.patch
git commit -am "Add search, ping and download endpoints"
git push -u origin demo/vulnerable-change
gh pr create --base main --head demo/vulnerable-change --fill
```

```bash
git checkout -b demo/safe-change main
git apply demo/safe-change.patch
git commit -am "Add health endpoint"
git push -u origin demo/safe-change
gh pr create --base main --head demo/safe-change --fill
```

취약한 변경의 PR은 2~4분 뒤 체크가 실패하고 코멘트에 발견이 파일, 줄 번호와 함께 표시됩니다. 안전한 변경의 PR은 체크가 통과합니다. 스캔이 끝나지 못하면 체크가 실패하고 코멘트에 `스캔 미완료`가 표시됩니다.

에이전트가 실행한 명령은 워크플로의 Scan 단계 로그에서, Codex Security의 리포트와 위협 모델은 `codex-security-results` 아티팩트에서 확인합니다.

## self-hosted 러너 (선택)

러너를 AWS 계정의 Amazon EKS에서 실행하려면 클러스터를 만들고 러너를 등록합니다.

```bash
export CLUSTER_NAME=bma-security-ops-runners
ADMIN_CIDR=$(curl -s https://checkip.amazonaws.com)/32 envsubst < runners/eks/cluster.yaml | eksctl create cluster -f - --kubeconfig .secreview.kubeconfig
KUBECONFIG=$PWD/.secreview.kubeconfig runners/register.sh "$GITHUB_REPO"
```

클러스터 이름과 리전은 `CLUSTER_NAME`, `AWS_REGION`에서 읽습니다. 러너 레이블을 바꾸려면 `RUNNER_LABEL`을 지정합니다.

등록 토큰은 1시간 동안 유효하므로 그 뒤에는 `runners/register.sh`를 다시 실행합니다. 러너가 준비되면 저장소 변수 `RUNNER_LABELS`를 `["self-hosted","linux"]`로 설정합니다.

## 테스트

```bash
(cd invoker && uv run pytest -q)
uv run --with pytest pytest tests/vm_scripts -q
(cd SecReviewAgent/agentcore/cdk && npm ci && npm test)
```

## 정리

```bash
cd SecReviewAgent
agentcore remove all --yes
agentcore deploy --region "$AWS_REGION" --yes
```

EKS 클러스터를 만들었다면 함께 삭제합니다.

```bash
eksctl delete cluster --name "$CLUSTER_NAME" --region "$AWS_REGION"
```

삭제 후에도 CloudWatch 로그 그룹 4개가 남고, Amazon ECR 저장소의 AWS KMS 키는 삭제 대기 상태로 30일 동안 남습니다. 기존 GitHub OIDC 공급자를 재사용했다면 그 공급자도 그대로 있습니다.

## 보안

- 이 리뷰의 결과만으로 머지를 결정하지 않습니다. PR의 코드가 에이전트를 속여 "발견 없음" 결과를 내게 할 수 있습니다.
- 포크에서 온 PR은 사람이 검토합니다. 워크플로는 포크 PR을 스캔하지 않고, GitHub는 건너뛴 체크를 통과로 표시합니다.
- 워크플로 파일과 `invoker/` 디렉터리의 변경에는 CODEOWNERS 리뷰를 요구합니다.
- `sample-app/`과 `demo/vulnerable-change.patch`는 시연용입니다. 배포하지 않습니다.

## License

이 샘플은 MIT-0 라이선스를 따릅니다. 저장소 루트의 [LICENSE](../LICENSE)를 참고하세요.
