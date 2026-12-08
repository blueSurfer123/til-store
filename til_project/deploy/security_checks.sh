#!/usr/bin/env bash
# Run ON the EC2 instance (as your sudo user) and screenshot the output for the report.
# Usage: bash security_checks.sh [site-host]
# Numbers refer to the A3 security requirements. Each section says what a pass looks like.
#
# The HTTP checks use the site's real name or IP so nginx picks the real server block and
# Django's ALLOWED_HOSTS accepts the request, while --connect-to keeps the connection on
# this machine (it works for a domain or a bare IP, unlike --resolve which skips IPs).
# Default host: the first DJANGO_ALLOWED_HOSTS entry in the deployed .env.
#
# Bash only writes history on logout, so run `history -c` in this shell before the
# screenshot, and log out/in once after any session where a secret was typed.

ENV_FILE="${ENV_FILE:-}"
if [ -z "$ENV_FILE" ]; then
    for f in /srv/til-store/.env /home/ubuntu/Fri-13-16-05/.env; do
        if sudo test -f "$f"; then ENV_FILE="$f"; break; fi
    done
fi
SITE="${1:-$( [ -n "$ENV_FILE" ] && sudo grep -m1 '^DJANGO_ALLOWED_HOSTS=' "$ENV_FILE" | cut -d= -f2 | cut -d, -f1)}"
if [ -z "$SITE" ]; then echo "Pass the site's domain or IP: bash $0 <site-host>"; exit 1; fi
LOCAL=(--connect-to "$SITE:443:127.0.0.1:443" --connect-to "$SITE:80:127.0.0.1:80")
echo "== checking https://$SITE via 127.0.0.1 (env file: ${ENV_FILE:-not found}) =="

echo
echo "== 12 SSH: key-only login =="
echo "   want: passwordauthentication no, kbdinteractiveauthentication no,"
echo "         permitemptypasswords no, pubkeyauthentication yes, permitrootlogin no/prohibit-password"
sudo sshd -T | grep -Ei '^(passwordauthentication|kbdinteractiveauthentication|challengeresponseauthentication|permitemptypasswords|pubkeyauthentication|permitrootlogin) '
echo "-- authorized keys (want: only the team's expected key(s))"
for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do
    sudo test -f "$f" && sudo awk -v f="$f" 'NF {print f": "$1, $NF}' "$f"
done

echo
echo "== 11 private keys on the server (want: no output) =="
# Matches by content, so a key with no extension (e.g. a copied 'til-store') is still found.
# The TLS key under /etc/letsencrypt and the default /etc/ssl key are expected and skipped.
sudo grep -rlI --exclude-dir=proc --exclude-dir=sys --exclude-dir=letsencrypt \
    -e '-----BEGIN .*PRIVATE KEY-----' /home /root /srv /opt /tmp /var/tmp /etc 2>/dev/null \
    | grep -v '^/etc/ssl/private/ssl-cert-snakeoil.key$' \
    | grep -v '^/etc/ssh/ssh_host_'
sudo find / -xdev \( -name '*.pem' -o -name '*.ppk' -o -name 'id_rsa' -o -name 'id_ecdsa' -o -name 'id_ed25519' \) \
    -not -path '/etc/letsencrypt/*' -not -path '/etc/ssl/*' -not -path '/usr/*' -not -path '/snap/*' \
    -not -path '/proc/*' -not -path '*/site-packages/*' 2>/dev/null

echo
echo "== 10 secrets in command history (want: no output) =="
HIST_FILES=$(sudo sh -c 'ls -d /root/.bash_history /root/.psql_history /root/.python_history /root/.mysql_history \
    /home/*/.bash_history /home/*/.psql_history /home/*/.python_history /home/*/.mysql_history \
    /var/lib/postgresql/.psql_history /var/lib/postgresql/.bash_history 2>/dev/null')
echo "files checked: ${HIST_FILES:-none}" | tr '\n' ' '; echo
[ -n "$HIST_FILES" ] && sudo grep -HniE \
    'password|passwd|secret|api_key|PGPASSWORD|sk_live|sk_test|pk_live|whsec_|set_password|chpasswd|SECRET_KEY' \
    $HIST_FILES

echo
echo "== 9 .env permissions (want: 600, owned by the app user) =="
[ -n "$ENV_FILE" ] && sudo stat -c '%a %U:%G %n' "$ENV_FILE"

echo
echo "== 2 DB app role privileges (want: no superuser/createdb/createrole, can_create = f) =="
sudo -u postgres psql -c "\du til_app" -c "SELECT has_schema_privilege('til_app','public','CREATE') AS can_create;"

echo
echo "== firewall: ufw (want: active, allow 22/80/443 only) =="
sudo ufw status verbose
echo "   (also screenshot the EC2 security group inbound rules from the AWS console)"

echo
echo "== listening ports (want: 22/80/443 public; 5432, 6379 (Redis), 8001 (Daphne) and uWSGI on 127.0.0.1 or a unix socket only) =="
sudo ss -tlnp

echo
echo "== 3 HTTPS: certificate and renewal (want: valid dates, certbot.timer enabled) =="
echo | openssl s_client -connect 127.0.0.1:443 -servername "$SITE" 2>/dev/null | openssl x509 -noout -subject -issuer -dates
systemctl is-enabled certbot.timer 2>/dev/null || systemctl list-timers --all 2>/dev/null | grep -i certbot
echo "-- HTTP redirect (want: 301 -> https)"
curl -sI "${LOCAL[@]}" "http://$SITE/" | head -3

echo
echo "== 4/5 debug off, no stack trace (want: PASS) =="
BODY=$(curl -sk "${LOCAL[@]}" "https://$SITE/this-page-does-not-exist")
if echo "$BODY" | grep -qiE 'Traceback|DEBUG = True|Request Method:|Django Version|technical_500'; then
    echo "FAIL: debug page / stack trace returned"
else
    echo "PASS: $(echo "$BODY" | grep -o '<title>[^<]*</title>')"
fi

echo
echo "== 9 sensitive paths over HTTP (want: 403/404/400 for all, never 200) =="
# The '/static../' and '/media../' paths catch the nginx 'alias' missing-trailing-slash traversal.
for p in /etc/passwd /../../etc/passwd /.env /.git/config /manage.py /til_project/settings.py \
         /backend/views.py /db.sqlite3 /private_media/ /requirements.txt \
         /static/../manage.py /static../til_project/settings.py /static../.env \
         /media../til_project/settings.py /media/../manage.py; do
    printf '%-38s -> ' "$p"; curl -sk -o /dev/null -w '%{http_code}\n' --path-as-is "${LOCAL[@]}" "https://$SITE$p"
done
