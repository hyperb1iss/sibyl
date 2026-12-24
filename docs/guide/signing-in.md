---
title: Signing In
description: Sign in to Sibyl in the browser and on the command line, and fix a sign-in that fails
---

# Signing In

This page is for anyone who uses a Sibyl server: how to sign in, stay signed in, and get back in
when something goes wrong. If you run the server, see
[Single Sign-On](../deployment/single-sign-on.md) and
[Authentication](../deployment/environment.md#authentication) for its settings.

## In the Browser

Open your server's address, such as `https://sibyl.example.com`. The sign-in screen shows what your
server accepts: an email and password, a button for your company's sign-in, or both.

### With an Email and Password {#local-sign-in-default}

On a new server, the first account you create owns the server. After that, people join by
[invitation](../admin/inviting-users.md): open the link you were sent, and sign up with the email
address it was made for. Any other address is refused. Some servers also let anyone create an
account, and then the screen has a **create an account** link.

### With Your Company Account

Choose the button for your company's sign-in, and follow its steps. Sibyl creates your account the
first time, and your company decides your role each time. You have no Sibyl password. Sibyl signs
you out after an hour, unless your administrator changed that, and you sign in the same way again.

If your email address changes, you keep the same Sibyl account.

## On the Command Line

[`sibyl setup`](../cli/setup.md) signs you in when it connects a machine. To sign in again:

```bash
sibyl auth login
sibyl auth status
```

`sibyl auth login` opens the browser and waits up to ten minutes for you to approve. On a machine
without a browser, use `sibyl auth login --no-browser` and open the address it prints on another
device. When it worked, `sibyl auth status` ends with:

```
✓ Auth is valid (server: https://sibyl.example.com/api)
```

Agents that use the `sibyl` command share this login. An [MCP client](./mcp.md) signs in by itself,
or with an API key. A script or a CI job needs an [API key](../cli/organizations.md#api-keys) or a
[bot account](./bot-accounts.md).

## Forgot Your Password

On the sign-in screen, choose **forgot your password?**, enter your email, and submit. Sibyl sends a
link that works for one hour. The answer on the screen is the same whether or not the account
exists. The new password signs you out everywhere, so sign in again on each device and terminal.

If no email arrives, the server may not be able to send any. Ask your administrator to
[set up email](../deployment/environment.md#email). If you sign in with your company account, reset
your password there instead.

## See or End Your Sessions

In the web app, open **settings**, then **security**. It lists every browser and device where you
are signed in, and you can end any of them. `sibyl auth logout` only removes the login saved on that
machine.

## When Sign-In Fails

| You see                                                            | What to do                                                                                         |
| ------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------- |
| `Invalid email or password.`                                       | Check the address, or [reset the password](#forgot-your-password)                                  |
| `Account creation requires an invitation.`                         | Ask an owner or admin of your organization to [invite you](../admin/inviting-users.md)             |
| `Invitation is not valid for this account.`                        | Use the email address the invitation was made for. It may also have expired; ask for a new one     |
| `Use your organization sign-in provider.`                          | This server does not take passwords. Use the company button. On your own Docker install, see below |
| `No sign-in providers are configured.`                             | Nobody can sign in with a password or a company account. On your own Docker install, see below     |
| `OIDC identity is missing a Sibyl role claim`                      | Your company account has no Sibyl role. Ask your administrator to assign one                       |
| `Something went wrong. Please try again.` after the company button | Your company's sign-in refused. Ask your administrator whether your account may use Sibyl          |
| The company button is missing                                      | The administrator has not [turned it on](../deployment/single-sign-on.md)                          |
| `No auth token found` from `sibyl auth status`                     | Run `sibyl auth login`                                                                             |

### Password Sign-In on a Docker Install

A server that a CLI older than version 1.7 started with `sibyl up` or `sibyl docker` stops accepting
passwords as soon as its first account exists: "Local sign-in is disabled for this instance." To fix
it, update the CLI and run `sibyl docker upgrade`. That turns password sign-in on and keeps your
data. Sessions and API keys that work go on working.
