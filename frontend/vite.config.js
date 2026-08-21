import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // 3100, not 3000. Port 3000 is the most contested port on a developer's machine, and a second
  // project binding [::1]:3000 while this one binds *:3000 does not collide — both listen, and the
  // more specific binding wins, so http://localhost:3000 silently served the OTHER project's admin
  // console. The Docker image is unaffected: its CMD passes --port 3000 explicitly.
  server: {
    port: 3100,
    host: true,
    // Fail if 3100 is taken instead of quietly moving to 3101. Vite's default is to drift to the
    // next free port, and the drift is invisible unless you read the startup line — the browser
    // then loads happily from an origin the API's CORS allowlist has never heard of, and the only
    // symptom is "blocked by CORS policy" on login, which points at the wrong thing entirely.
    // Better to be told the port is busy.
    strictPort: true,
  },
});
