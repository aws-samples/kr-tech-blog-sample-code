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

- BMA 프리뷰 리전(`us-east-1`, `us-east-2`, `us-west-2`)의 AWS 계정. 리전마다 쓸 수 있는 모델이 다르며, 이 문서의 명령은 아래 두 모델을 모두 쓸 수 있는 `us-east-1`을 기준으로 합니다.
- Amazon Bedrock의 OpenAI 모델 접근(`openai.gpt-6-astra` 또는 `openai.gpt-5.6-sol`)
- 배포 권한이 있는 AWS 자격증명
- Node.js 20.12 이상, [uv](https://docs.astral.sh/uv/), AWS CLI, GitHub CLI(`gh`)
- 새 저장소를 만들 수 있는 GitHub 계정
- AgentCore CLI

```bash
npm install -g @aws/agentcore@1.2.0
```

## 1. 내 저장소로 옮기기

워크플로는 저장소 루트의 `.github/workflows/`에 있어야 실행됩니다. 이 디렉터리만 복사해 GitHub에 새 비공개 저장소로 등록합니다.

```bash
git clone https://github.com/aws-samples/kr-tech-blog-sample-code.git
cp -R kr-tech-blog-sample-code/bma-security-ops my-security-review
cd my-security-review
git init -b main
git add -A
git commit -m "Initial commit"
gh repo create <owner>/<name> --private --source . --push
```

`gh repo create`의 푸시가 `workflow` 권한 오류로 거부되면 `gh auth refresh --scopes workflow`를 실행한 뒤 `git push -u origin main`으로 다시 푸시합니다.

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

첫 번째 명령이 출력한 접두사에 `@`가 있으면 그 값을 그대로 `GITHUB_OIDC_SUBJECT_PREFIX`에 지정하고, 두 번째 명령이 ARN을 출력하면 그 ARN을 `GITHUB_OIDC_PROVIDER_ARN`에 지정합니다. 해당하지 않는 변수는 생략합니다.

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
| `BMA_RUNTIME_ARN` | `SecReviewAgent/agentcore/.cli/deployed-state.json`에서 `bmaSession` 항목의 `runtimeArns`에 있는 ARN |
| `BMA_SESSION_ROLE_ARN` | 같은 파일에서 `bmaSession` 항목의 `roleArn` |
| `BMA_MODEL_ID` | `openai.gpt-6-astra` |
| `FAIL_ON_SEVERITY` | (선택) 체크를 실패시킬 최소 심각도. 기본 `high` |
| `UPLOAD_SARIF` | (선택) 발견을 GitHub 코드 검사에 올릴지 여부. 기본 `true` |
| `SCAN_RETRIES` | (선택) 자동 재시도 횟수. 기본 `0` |
| `RUNNER_LABELS` | (선택) self-hosted 러너를 쓰려면 `["self-hosted","linux"]` |

스택 출력은 다음 명령으로 확인합니다.

```bash
aws cloudformation describe-stacks --stack-name AgentCore-SecReviewAgent-default --region "$AWS_REGION" --query 'Stacks[0].Outputs'
```

코드 검사는 공개 저장소와 GitHub Code Security를 켠 조직 소유 저장소에서만 쓸 수 있습니다. 그 밖의 저장소에서는 `UPLOAD_SARIF`를 `false`로 등록합니다. 등록하지 않으면 업로드 단계가 실패하여 안전한 변경의 PR에서도 체크가 실패합니다.

## 4. 시연

`SecReviewAgent` 디렉터리에서 저장소 루트로 돌아가 PR 두 개를 엽니다.

```bash
cd ..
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

체크가 실패한 PR의 머지를 막으려면 저장소의 Settings에서 Branches를 선택하고 Add classic branch protection rule을 눌러 브랜치 보호 규칙을 만듭니다. Branch name pattern에 `main`을 입력하고, Require status checks to pass before merging을 선택한 뒤 `Codex Security (BMA)`를 추가합니다. 이 체크는 저장소에서 한 번 통과한 뒤에야 고를 수 있으며, GitHub Free 플랜은 비공개 저장소의 브랜치 보호를 지원하지 않습니다.

에이전트가 실행한 명령은 워크플로의 Scan 단계 로그에서, Codex Security의 리포트와 위협 모델은 `codex-security-results` 아티팩트에서 확인합니다.

## self-hosted 러너 (선택)

러너를 AWS 계정의 Amazon EKS에서 실행하려면 클러스터를 만들고 러너를 등록합니다. 이 절의 명령을 실행하려면 [eksctl](https://docs.aws.amazon.com/eks/latest/eksctl/installation.html), kubectl, gettext의 envsubst도 설치되어 있어야 합니다. 클러스터 생성에는 15~20분이 걸립니다.

```bash
export CLUSTER_NAME=bma-security-ops-runners
ADMIN_CIDR=$(curl -s https://checkip.amazonaws.com)/32 envsubst < runners/eks/cluster.yaml | eksctl create cluster -f - --kubeconfig .secreview.kubeconfig
KUBECONFIG=$PWD/.secreview.kubeconfig runners/register.sh "$GITHUB_REPO"
```

클러스터 이름과 리전은 `CLUSTER_NAME`, `AWS_REGION`에서 읽습니다. 러너 레이블을 바꾸려면 `RUNNER_LABEL`을 지정합니다.

러너가 준비되면 저장소 변수 `RUNNER_LABELS`를 `["self-hosted","linux"]`로 설정합니다. 러너는 작업 하나를 마칠 때마다 종료하고 새로 등록하는데, 등록 토큰은 1시간 동안만 유효합니다. 그 뒤에는 `runners/register.sh`를 다시 실행합니다. 등록된 러너가 없으면 PR의 체크는 대기 상태로 남습니다.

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

삭제 후에도 CloudWatch 로그 그룹 4개가 남고, 배포할 때 켜진 Transaction Search도 꺼지지 않습니다. Amazon ECR 저장소의 AWS KMS 키는 삭제 대기 상태로 30일 동안 남습니다. 기존 GitHub OIDC 공급자를 재사용했다면 그 공급자도 그대로 있습니다. 첫 배포가 AWS CDK 부트스트랩 스택인 CDKToolkit을 만들었다면 그 스택도 남으며, 다른 CDK 앱이 쓰지 않을 때만 삭제합니다.

## 보안

- 이 리뷰의 결과만으로 머지를 결정하지 않습니다. PR의 코드가 에이전트를 속여 "발견 없음" 결과를 내게 할 수 있습니다.
- 포크에서 온 PR은 사람이 검토합니다. 워크플로는 포크 PR을 스캔하지 않고, GitHub는 건너뛴 체크를 통과로 표시합니다.
- 워크플로 파일과 `invoker/` 디렉터리의 변경에는 CODEOWNERS 리뷰를 요구합니다.
- `sample-app/`과 `demo/vulnerable-change.patch`는 시연용입니다. 배포하지 않습니다.

## License

이 샘플은 MIT-0 라이선스를 따릅니다. 저장소 루트의 [LICENSE](../LICENSE)를 참고하세요.
