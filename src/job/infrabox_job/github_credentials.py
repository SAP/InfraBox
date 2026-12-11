"""Repository-scoped HTTPS credentials for Git inside job containers."""
import shlex


def github_app_git_config(host, tokens, existing=''):
    # Git URL rewrites are case-sensitive and match partial repository names.
    # Use Git's credential protocol instead; the job only needs a POSIX shell
    # and tr, without installing a helper file or Python in its image.
    helper = [
        '!f() {',
        '[ "$1" = get ] || return 0;',
        'protocol=; host=; path=;',
        'while IFS="=" read -r key value; do',
        'case "$key" in',
        'protocol) protocol=$value ;; host) host=$value ;; path) path=$value ;;',
        'esac; done;',
        '[ "$protocol" = https ] || return 0;',
        'repository=$(printf \'%s/%s\' "$host" "$path" | LC_ALL=C tr \'[:upper:]\' \'[:lower:]\');',
        'case "$repository" in',
    ]
    for repository, token in sorted(tokens.items()):
        prefix = host.lower() + '/' + repository.lower()
        patterns = [shlex.quote(prefix + suffix) + wildcard
                    for suffix, wildcard in (('', ''), ('.git', ''), ('/', '*'), ('.git/', '*'))]
        helper.append("%s) printf '%%s\\n' username=x-access-token %s ;;" % (
            '|'.join(patterns), shlex.quote('password=' + token)))
    helper.append('esac; }; f')
    scope = 'credential.https://' + host
    entries = [
        scope + '.useHttpPath=true',
        # Do not allow an image's cached credentials to override the App or
        # receive its tokens through the credential protocol's store action.
        scope + '.helper=',
        scope + '.helper=' + ' '.join(helper),
    ]
    # GIT_CONFIG_PARAMETERS works with Git older than 2.31. Git requires
    # every entry to be quoted, even if shlex.quote would leave it unchanged.
    return ' '.join([existing] + [
        "'" + entry.replace("'", "'\\''") + "'" for entry in entries]).strip()
