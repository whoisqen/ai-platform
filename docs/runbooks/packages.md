# Public access to packages

A new package in GitHub Packages is private. Each package is switched to public access by hand once: the GitHub REST API has no method for changing visibility.

**Warning:** a public package cannot be made private again. Before switching, make sure the image contains no secrets, real documents or prod values.

## When

After the first successful publication of a new image by the `images-changed` pipeline from the `main` branch. Later versions of the same image stay public.

## Steps

Package administrator rights are required (the repository owner).

1. Open <https://github.com/whoisqen?tab=packages> and select the `ai-platform/<name>` package.
2. Check that the package is linked to the `whoisqen/ai-platform` repository.
3. Open **Package settings** on the right.
4. In the **Danger Zone** section, click **Change visibility**, select **Public**, type the package name and confirm.

## Check

The pull must succeed without logging in to GitHub. Commands are run from the repository root:

```bash
DOCKER_CONFIG="$(mktemp -d)" docker pull ghcr.io/whoisqen/ai-platform/<name>:main
mise exec -- tests/images/verify_test.sh ghcr.io/whoisqen/ai-platform/<name>:main
```

The second command also checks amd64 and arm64, the signature and the SBOM. It needs the `jq` program. Without arguments it checks all images of the repository.

## If it did not work

- `denied` or `unauthorized` during the pull: the package is still private.
- The package is not in the list: check in Actions whether the `publish` job passed. To rebuild all images, run `images-changed` by hand from the `main` branch.
- `denied` in the `publish` job for an existing package: in **Package settings** → **Manage Actions access**, add the `whoisqen/ai-platform` repository with the **Write** role.
