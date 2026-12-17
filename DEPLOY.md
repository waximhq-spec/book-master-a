# Put Book Master AI online (GitHub + Vercel + Supabase)

1. **GitHub**: upload every file and folder of this project to your empty repo (Add file > Upload files), then Commit.
2. **Supabase**: open your `book-master-ai` project > Connect > *Transaction pooler* and copy the connection string.
   Replace `[YOUR-PASSWORD]` with the database password (Project Settings > Database > Reset password if you don't have it).
3. **Vercel**: Add New > Project > import the GitHub repo. Leave the settings alone. Before pressing Deploy, open
   *Environment Variables* and add:
   - `APP_PASSWORD` = the password for the website
   - `DATABASE_URL` = the Supabase connection string from step 2
4. Press Deploy. Open the site, enter any username and the APP_PASSWORD, go to Settings (top right), choose Gemini and paste your API key.

From then on, every change pushed to GitHub is deployed automatically.
