# Deploy Scout on Render with Supabase

This deployment starts with empty tables. It leaves existing DynamoDB data and AWS
resources alone. Render builds the React app and FastAPI serves it alongside the
API. The Python laptop agent runs on the user's machine. The local Vite workflow
still uses port 8787 and file storage by default.

## 1. Prepare a Supabase project

1. Open [Supabase](https://supabase.com/dashboard), create a Free project, select
   a region close to Render, and save the database password privately.
2. In SQL Editor, open a new query, paste all of [backend/supabase.sql](backend/supabase.sql)
   and run it. The two tables are in the private schema named `scout`.
3. Click Connect and choose the **Session pooler** URI on port 5432.
   Replace the password placeholder including brackets with your URL-encoded
   database password. Append `?sslmode=require` (or `&sslmode=require` if the
   URI already contains a query). Keep the username and hostname Supabase supplies.
   This deployment uses PostgreSQL directly and needs no Supabase API key.

## 2. Publish the changes to a separate GitHub branch

From the repository root in CMD, check the staged diff before committing.
These paths omit the unrelated local lockfile edit.

```cmd
git switch -c render-supabase
git add .gitignore README.md RENDER.md render.yaml backend/dev_server.py backend/requirements.txt backend/shared/store.py backend/shared/postgres_store.py backend/supabase.sql backend/tests/test_render.py frontend/src/App.tsx frontend/src/api.ts frontend/src/components/AgentCommand.tsx
git diff --cached --stat
git commit -m "Deploy Scout on Render with Supabase PostgreSQL"
git push -u origin render-supabase
```

## 3. Deploy the Blueprint

1. In [Render](https://dashboard.render.com/), choose **New → Blueprint**.
   Connect GitHub, select Scout and the branch containing `render.yaml`.
   Use the repository root. The Blueprint creates one Free web service.
2. Set **SCOUT_DATABASE_URL** to the completed pooler URI. Review and deploy.
   Render supplies the public URL and port. Leave VITE_API_URL, SESSIONS_TABLE,
   PUBLIC_API_BASE and AWS credentials unset.
3. For AI scoring, open the service's Environment page and add **GROQ_API_KEY**
   as a secret value. Save and redeploy. Without it Scout uses heuristic scoring.
   Keep both secrets out of Git, frontend variables and screenshots.

## 4. Check the deployment

1. Open the service URL with `/health` appended. Check for `"ok":true` and
   `"storage":"postgres"`. Startup checks both tables. A configured AI provider
   alone does not verify that its key works.
2. Stop any local Scout backend or agent using port 9877. Open the Render site,
   generate a fresh code, and copy the command. Verify it points to your Render
   host before running it in PowerShell. Leave the window open.
3. Wait for **Laptop linked**. Check a public repository and a small non-sensitive
   local folder. Confirm a completed session in Supabase with
   `select data->>'status', count(*) from scout.sessions group by 1;`.
4. Click Stop and verify the agent exits. Keep pairing codes private. Anyone with
   a code can queue scans for the linked machine. Sessions can retain file paths,
   snippets and machine details. Use test projects and restrict sharing until
   authentication, rate limits and data retention controls are in place.

If startup fails, check the Render logs, database password encoding, pooler host,
port, and SQL schema. Free services can sleep. Give the first request time to wake
the server. Keep AWS available until you verify both flows. Moving the app does
not stop any existing AWS charges.

References: [Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres),
[Render Blueprints](https://render.com/docs/infrastructure-as-code),
[Render Free limits](https://render.com/docs/free).
