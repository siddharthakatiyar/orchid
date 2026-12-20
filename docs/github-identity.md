# GitHub identity for one private repository

By default Orchid uses the service GitHub login. For a second login, set these
systemd service options, replacing the example repository and encrypted path.

```ini
[Service]
Environment=ORCHID_GITHUB_CREDENTIAL_REPO=owner/repository
LoadCredentialEncrypted=github-repo:/etc/credstore.encrypted/orchid-sandbox
```

Use a repository-scoped credential with contents and pull request write access.
Encrypt it from standard input with systemd-creds encrypt --name=github-repo.
Use the HTTPS remote. Orchid compares the normalized owner and repository
case-insensitively and requires github.com without an explicit port. A missing
credential for that target stops fetch and publication. Other repositories
retain their usual login. The setting routes requests and cannot narrow the
GitHub permissions of the supplied token. Treat the service account and VM
as trusted. Rotate the encrypted credential and restart when idle after rotation.
