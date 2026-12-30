# AdvisorSubscription AWS Setup Guide

This click-by-click guide walks you through setting up `AdvisorSubscription` on AWS (`ca-central-1`) from scratch — including MongoDB Atlas, Gemini, Gmail App Password, AWS SSM Parameter Store, IAM, AWS Lambda, GitHub Actions OIDC, EventBridge Scheduler, CloudWatch Alarms, and smoke-testing.

> **Placeholder notice:** Replace values like `YOUR_ACCOUNT_ID`, `YOUR_GITHUB_USERNAME`, `cluster.example.mongodb.net`, and `yourname.homeadvisor@gmail.com` with your own values. Never commit real credentials to this public repository.

---

## 1. Create a Read-Only MongoDB Atlas M0 User

1. Sign in to **MongoDB Atlas** and open your project.
2. In the left sidebar under **Security**, click **Database Access**.
3. Click **+ Add New Database User**.
4. Choose **Password** authentication.
5. Enter a username such as `advisor_ro` and generate a strong random password (save it temporarily in your password manager).
6. Under **Database User Privileges**, select **Built-in Role** → **Only read any database** (or grant **Specific Privileges** → `read` on database `homeapp`).
7. Click **Add User**.
8. Go to **Database** → **Connect** → **Drivers** (Python) and copy the connection string.
9. Replace the username/password with your new read-only user to form `MONGO_RO_URI`:
   ```text
   mongodb+srv://advisor_ro:YOUR_STRONG_PASSWORD@cluster.example.mongodb.net/?retryWrites=true&w=majority
   ```

---

## 2. Create a Google AI Studio Gemini API Key

1. Go to [Google AI Studio](https://aistudio.google.com/) and sign in.
2. Open **API keys** → **Create API key** in a **billed/credited** Google Cloud project (paid tier ensures Google excludes API prompts from model training).
3. Copy the generated key and save it temporarily in your password manager for Step 4.
4. Keep `LLM_PROVIDER=gemini` and `LLM_MODEL=gemini-2.5-pro`.

---

## 3. Create a Dedicated Sender Gmail Account & App Password

Using a dedicated sender-only Gmail keeps your personal Google account isolated.

1. Create a free Gmail account, e.g., `yourname.homeadvisor@gmail.com`.
2. Open **Google Account** → **Security**.
3. Turn on **2-Step Verification** (required before App Passwords become available).
4. Once 2FA is active, go to **Security** → **App passwords** (or search *App passwords* in the Google Account search bar).
5. Create a new App Password named `AdvisorSubscription`.
6. Copy the **16-character App Password** (remove spaces when storing it in SSM).

---

## 4. Store Secrets in AWS SSM Parameter Store (`ca-central-1`)

Standard-tier SSM Parameter Store parameters are **$0/month**.

1. Sign in to the **AWS Management Console** and verify the region selector (top right) is **Canada (Central) `ca-central-1`**.
2. Open **Systems Manager** → in the left sidebar under **Application Management**, click **Parameter Store**.
3. Click **Create parameter** and create these **3** parameters using **Tier: Standard** and **Type: SecureString** (default KMS key `alias/aws/ssm`):

| Parameter Name | Type | Value |
| --- | --- | --- |
| `/advisor-subscription/mongo_ro_uri` | `SecureString` | Your read-only MongoDB Atlas URI from Step 1 |
| `/advisor-subscription/llm_api_key` | `SecureString` | Your Gemini API key from Step 2 |
| `/advisor-subscription/smtp_app_password` | `SecureString` | Your 16-character Gmail App Password (no spaces) from Step 3 |

4. Confirm all three appear under **My parameters** with prefix `/advisor-subscription/`.

---

## 5. Create the Lambda Execution Role & Function

### 5a. Create the IAM Execution Role

1. Open **IAM** → **Roles** → **Create role**.
2. Choose **AWS service** → **Lambda** → click **Next**.
3. Skip adding managed policies on the next screen (click **Next**).
4. Set **Role name** to `lambda-home-advisor-subscription-role` and click **Create role**.
5. Open the newly created role → **Permissions** → **Add permissions** → **Create inline policy** → switch to the **JSON** tab and paste:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudWatchLogs",
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:ca-central-1:YOUR_ACCOUNT_ID:log-group:/aws/lambda/lambda-home-advisor-subscription:*"
    },
    {
      "Sid": "ReadAdvisorSSMSecrets",
      "Effect": "Allow",
      "Action": [
        "ssm:GetParameters"
      ],
      "Resource": "arn:aws:ssm:ca-central-1:YOUR_ACCOUNT_ID:parameter/advisor-subscription/*"
    }
  ]
}
```

6. Replace `YOUR_ACCOUNT_ID` with your 12-digit AWS account ID, name the policy `AdvisorSubscriptionExecutionPolicy`, and click **Create policy**.

### 5b. Create the Lambda Function

1. Open **AWS Lambda** (`ca-central-1`) → **Functions** → **Create function**.
2. Select **Author from scratch**:
   - **Function name:** `lambda-home-advisor-subscription`
   - **Runtime:** `Python 3.14`
   - **Architecture:** `x86_64`
   - **Permissions:** expand *Change default execution role* → **Use an existing role** → select `lambda-home-advisor-subscription-role`.
3. Click **Create function**.
4. Open **Configuration** → **General configuration** → **Edit**:
   - **Memory:** `512 MB`
   - **Timeout:** `10 min 0 sec` (**`600s`**)
   - Click **Save**.
5. Open the **Code** tab → scroll down to **Runtime settings** → **Edit**:
   - **Handler:** `advisor_subscription.handler.handler`
   - Click **Save**.
6. Open **Configuration** → **Environment variables** → **Edit** and add these non-secret variables:

| Key | Value |
| --- | --- |
| `USE_SSM` | `true` |
| `SSM_PREFIX` | `/advisor-subscription` |
| `LLM_PROVIDER` | `gemini` |
| `LLM_MODEL` | `gemini-2.5-pro` |
| `LLM_HTTP_TIMEOUT_SECONDS` | `120.0` |
| `MONGO_DATABASE` | `homeapp` |
| `SMTP_SENDER_EMAIL` | `yourname.homeadvisor@gmail.com` |
| `RECIPIENT_EMAILS` | `you@example.com,partner@example.com` |
| `ANNUAL_SAVINGS_GOAL_CAD` | `50000.0` |
| `EXPECTED_MIN_MONTHLY_PAYCHECKS` | `4` |
| `TIMEZONE` | `America/Toronto` |

> **Note:** Do **not** add `AWS_REGION` manually — it is a reserved environment variable that AWS Lambda sets automatically from the function's region (`ca-central-1`).

7. Click **Save**.

---

## 6. Configure GitHub Actions OIDC Deployment

### 6a. Update Existing `GitHubActions-HomeApp` Trust Policy

Because the function name `lambda-home-advisor-subscription` matches the existing `lambda-home-*` pattern, no Lambda permission policy change is needed — only update the OIDC trust policy.

1. Open **IAM** → **Roles** → `GitHubActions-HomeApp`.
2. Open the **Trust relationships** tab → **Edit trust policy**.
3. In the `token.actions.githubusercontent.com:sub` condition, add `repo:YOUR_GITHUB_USERNAME/AdvisorSubscription:*` (converting the string to a JSON array if needed):

```json
"StringLike": {
  "token.actions.githubusercontent.com:sub": [
    "repo:YOUR_GITHUB_USERNAME/LambdaApps:*",
    "repo:YOUR_GITHUB_USERNAME/AdvisorSubscription:*"
  ]
}
```

> **Note (GitHub immutable OIDC subjects):** Newer repositories may enable `use_immutable_subject: true`, sending `repo:OWNER@OWNER_ID/REPO@REPO_ID:...` instead of `repo:OWNER/REPO:*`. Check yours with `gh api repos/YOUR_GITHUB_USERNAME/AdvisorSubscription/actions/oidc/customization/sub` and use the returned `sub_claim_prefix:*` in the trust policy if `sts:AssumeRoleWithWebIdentity` fails.

4. Click **Update policy**.
5. Copy the **Role ARN** (`arn:aws:iam::YOUR_ACCOUNT_ID:role/GitHubActions-HomeApp`).

### 6b. Add the GitHub Repository Secret

1. Open your **AdvisorSubscription** repository on GitHub.
2. Go to **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
3. Name: `AWS_ROLE_ARN`
4. Secret: paste `arn:aws:iam::YOUR_ACCOUNT_ID:role/GitHubActions-HomeApp`.
5. Click **Add secret**.
6. On the next push to `main` (or manual dispatch in **Actions** → **Deploy AdvisorSubscription**), CI runs tests/lint and deploys the zero-layer bundle to `lambda-home-advisor-subscription`.

---

## 7. Create the 3 EventBridge Scheduler Schedules (`America/Toronto`)

1. Open **Amazon EventBridge** (`ca-central-1`) → left sidebar → **Scheduler** → **Schedules**.
2. Click **Create schedule** for each row below. For all 3 schedules:
   - **Schedule pattern:** Recurring schedule → **Cron-based schedule**
   - **Time zone:** `America/Toronto`
   - **Flexible time window:** `Off`
   - **Target:** **AWS Lambda** → **Invoke** → `lambda-home-advisor-subscription`
   - **Retry policy:** `MaximumRetryAttempts: 1`
   - **Permissions:** Create new role for this schedule (default)

| Schedule Name | Cron Expression | Payload (JSON) |
| --- | --- | --- |
| `advisor-expense-monthly-report` | `cron(0 10 1 * ? *)` | `{"advisor":"expense_report","job":"monthly_report"}` |
| `advisor-expense-quarter-reminder-mar-dec` | `cron(0 10 30 3,12 ? *)` | `{"advisor":"expense_report","job":"quarter_reminder"}` |
| `advisor-expense-quarter-reminder-jun-sep` | `cron(0 10 29 6,9 ? *)` | `{"advisor":"expense_report","job":"quarter_reminder"}` |

> **Why these dates?** They fire 1 day before each quarter-end at 10:00 AM ET (Mar 30, Jun 29, Sep 29, Dec 30).

---

## 8. Set Up CloudWatch Alarms

### 8a. Logs Metric Filter Alarm on `ERROR`

1. Open **CloudWatch** (`ca-central-1`) → **Logs** → **Log groups** → `/aws/lambda/lambda-home-advisor-subscription` (run one Lambda test first if the log group does not exist yet).
2. Open the **Metric filters** tab → **Create metric filter**:
   - **Filter pattern:** `ERROR`
   - **Filter name:** `AdvisorSubscriptionErrorLogs`
   - **Metric namespace:** `AdvisorSubscription`
   - **Metric name:** `AdvisorErrorLogCount`
   - **Metric value:** `1`
   - Click **Next** → **Create metric filter**.
3. Select the new filter checkbox → **Create alarm**:
   - **Statistic:** `Sum`, **Period:** `5 minutes`
   - **Threshold:** Static, **Greater/Equal (`>=`)** `1`
   - **Notification:** Create/select an SNS topic subscribed to your email address.
   - **Alarm name:** `advisor-subscription-error-logs`
   - Click **Create alarm**.

### 8b. Lambda `Errors >= 1` Alarm

1. Open **CloudWatch** → **Alarms** → **All alarms** → **Create alarm**.
2. **Select metric** → **Lambda** → **By Function Name** → `lambda-home-advisor-subscription` → **Errors**.
3. Set **Statistic:** `Sum`, **Period:** `5 minutes`, **Threshold:** Static, **Greater/Equal (`>=`)** `1`.
4. Select the same SNS email topic.
5. **Alarm name:** `advisor-subscription-lambda-errors` → **Create alarm**.

---

## 9. Smoke-Testing

1. **Test quarter reminder (zero-LLM, dry run first):**
   Open **AWS Lambda** → `lambda-home-advisor-subscription` → **Test** and invoke:
   ```json
   {"advisor": "expense_report", "job": "quarter_reminder", "dry_run": true}
   ```
   Confirm `statusCode: 200` and `"sent": false`.

2. **Test quarter reminder (send real email):**
   ```json
   {"advisor": "expense_report", "job": "quarter_reminder"}
   ```
   Confirm `"sent": true` and check your inbox (and spam folder on first run).

3. **Test monthly report (dry run, then real send):**
   ```json
   {"advisor": "expense_report", "job": "monthly_report", "dry_run": true}
   ```
   Then remove `"dry_run": true` to confirm the full MongoDB → Gemini → HTML/CSV → Gmail SMTP flow works end-to-end.

4. **Verify CloudWatch Logs contain no secrets or financial data:**
   Confirm log lines only contain metadata like `advisor=...`, `job=...`, `turn=...`, `message_id=...`, and `attachment_count=...`.
