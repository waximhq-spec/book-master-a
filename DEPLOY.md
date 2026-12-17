# Put Book Master online (GitHub + Vercel + Supabase)

1. **GitHub**: upload every file and folder of this project to your empty repo (Add file > Upload files), then Commit.
2. **Supabase**: open your `book-master-ai` project > Connect > *Transaction pooler* and copy the connection string.
   Replace `[YOUR-PASSWORD]` with the database password (Project Settings > Database > Reset password if you don't have it).
3. **Vercel**: Add New > Project > import the GitHub repo. Leave the settings alone. Before pressing Deploy, open
   *Environment Variables* and add:
   - `APP_PASSWORD` = the password for the website
   - `DATABASE_URL` = the Supabase connection string from step 2
4. Press Deploy. Open the site and enter any username and the APP_PASSWORD. No API key is needed: narration runs in your browser.

From then on, every change pushed to GitHub is deployed automatically.

## Speed: keep the app next to the database

`vercel.json` pins the functions to `bom1` (Mumbai) because the Supabase project is in `ap-south-1` (Mumbai).
Each database query is a round trip, so a server on another continent makes every page feel slow. If your
database is elsewhere, change `regions` to the nearest Vercel region (for example `iad1` for `us-east-1`,
`fra1` for `eu-central-1`). The server also keeps its database connections between requests.
