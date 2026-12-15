# Frontend container for Cloud Run: a small nginx web server for the static files.
# The "unprivileged" image runs nginx as a normal user (not root) on port 8080.
FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html style.css app.js config.js /usr/share/nginx/html/
COPY vendor/ /usr/share/nginx/html/vendor/
