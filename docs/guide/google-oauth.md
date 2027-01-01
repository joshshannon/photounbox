# Step 1: Google Cloud OAuth 2.0 Setup

To download Takeout `.zip` exports directly from Google Drive (and optionally protect the Web UI with Sign in with Google), create a single Google Cloud OAuth 2.0 Web Application client.

One Google Cloud OAuth Client ID serves **all** Google accounts—you and your family members all connect through it.

::: warning Publish to Production Mode!
You **must** publish your Google Cloud OAuth consent screen to **Production** mode.

In Google Cloud's default **Testing** mode, OAuth 2.0 refresh tokens **expire automatically every 7 days**, which breaks unattended syncs. For personal use (you and your household), switching to **Production** mode does **not** require formal Google verification—you simply click **Advanced → Go to PhotoUnbox (unsafe)** once per account during initial sign-in.
:::

## Step-by-Step Instructions

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and create a project (for example, `PhotoUnbox`).
2. Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Navigate to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Audience / Branding**):
   - Choose **External** user type.
   - Enter an App Name (`PhotoUnbox`) and your contact email.
   - Under **Publishing status**, click **Publish App** (**Testing** → **In production**). Ignore any prompts to submit for formal verification.
4. Navigate to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - **Application type:** Web application
   - **Name:** `PhotoUnbox`
   - **Authorized redirect URIs:** Add your Web UI callback URL:
     ```text
     https://photounbox.example.com/oauth/callback
     ```
     *(Replace `https://photounbox.example.com` with the exact `BASE_URL` you will configure for PhotoUnbox.)*
5. Copy the generated **Client ID** (`GOOGLE_CLIENT_ID`) and **Client Secret** (`GOOGLE_CLIENT_SECRET`).

## OAuth Scope Choice

By default, PhotoUnbox requests `https://www.googleapis.com/auth/drive` so it can optionally delete processed Takeout archives from Drive when you enable `DELETE_FROM_DRIVE=true`.

If you prefer strictly read-only Google Drive access and plan to delete Takeout archives manually, set:

```dotenv
GOOGLE_DRIVE_SCOPE=https://www.googleapis.com/auth/drive.readonly
DELETE_FROM_DRIVE=false
```

Next: [Step 2: Deploy the Container](/guide/deployment)
