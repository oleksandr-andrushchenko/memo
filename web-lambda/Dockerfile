# Local static origin/proxy; production serves these files from S3 + CloudFront.
FROM nginx:1.28-alpine
COPY web-lambda/nginx.conf /etc/nginx/conf.d/default.conf
COPY web-lambda/index.html /usr/share/nginx/html/index.html
COPY static/vendor /usr/share/nginx/html/vendor/
COPY static/styles.css static/scripts.js static/share.mjs static/feed.mjs static/auth.mjs static/forms.mjs /usr/share/nginx/html/
