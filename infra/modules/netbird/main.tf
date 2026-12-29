# The NetBird server as cloud-init of the VPN instance (infra/modules/nodes); its rules are in rules/.
locals {
  images = {
    traefik   = "docker.io/library/traefik@sha256:1b619d8d1a5b81c0669c88bb131d09e8fbf578f5105e6d4bc516121ef7db0a09"          # v3.8.3
    dashboard = "docker.io/netbirdio/dashboard@sha256:45b05550f40e9c77843fd5c9d17f33a64274f0e89072296a078b9ebb6655b26c"      # v2.104.0
    server    = "docker.io/netbirdio/netbird-server@sha256:f120af4a588bd4e7eb7531af9a92c510b8e98f18eda168bbf3d01e2818186479" # 0.86.1
    client    = "docker.io/netbirdio/netbird@sha256:6cf2ab75e3359c54a4cb8afbbd97f06483e71baef842cb41ea989609cb8efadf"        # 0.86.1
    rclone    = "docker.io/rclone/rclone@sha256:62dae32d3bf7a5d665b6bdb184ae8a154f94a4ef3481de0172d9f25768166134"            # 1.76.1
  }

  url      = "https://${var.domain}"
  proxy_ip = "172.30.0.10"
  router   = nonsensitive(var.router_setup_key != null)
  restore  = nonsensitive(var.restore != null)

  service      = { restart = "unless-stopped", logging = { driver = "json-file", options = { max-size = "100m", max-file = "3" } }, security_opt = ["no-new-privileges:true"] }
  backend_path = "PathPrefix(`/relay`) || PathPrefix(`/ws-proxy/`) || PathPrefix(`/api`) || PathPrefix(`/oauth2`)"
  grpc_path    = "PathPrefix(`/signalexchange.SignalExchange/`) || PathPrefix(`/management.ManagementService/`)"

  services = merge(
    {
      traefik = merge(local.service, {
        image = local.images.traefik
        command = [
          "--providers.file.filename=/etc/traefik/dynamic.yaml",
          "--entrypoints.websecure.address=:443",
          # Long-lived gRPC streams.
          "--entrypoints.websecure.transport.respondingTimeouts.readTimeout=0",
          "--certificatesresolvers.acme.acme.email=${var.acme_email}",
          "--certificatesresolvers.acme.acme.storage=/letsencrypt/acme.json",
          # Only port 443 is open, so the challenge runs over TLS.
          "--certificatesresolvers.acme.acme.tlschallenge=true",
        ]
        ports    = ["443:443"]
        volumes  = ["/etc/netbird/traefik.yaml:/etc/traefik/dynamic.yaml:ro", "letsencrypt:/letsencrypt"]
        networks = { netbird = { ipv4_address = local.proxy_ip } }
      })
      dashboard = merge(local.service, {
        image    = local.images.dashboard
        env_file = ["/etc/netbird/dashboard.env"]
        networks = { netbird = {} }
      })
      netbird-server = merge(local.service, {
        image   = local.images.server
        command = ["--config", "/etc/netbird/config.yaml"]
        # No rule uses locations, and a fresh server would not start without the download.
        environment = { NB_DISABLE_GEOLOCATION = "true" }
        ports       = ["3478:3478/udp"]
        volumes     = ["/var/lib/netbird:/var/lib/netbird", "/etc/netbird/config.yaml:/etc/netbird/config.yaml:ro"]
        networks    = { netbird = {} }
      })
    },
    { for name in ["netbird-router"] : name => merge(local.service, {
      image        = local.images.client
      network_mode = "host"
      cap_add      = ["NET_ADMIN", "NET_RAW"]
      env_file     = ["/etc/netbird/router.env"]
      environment  = { NB_MANAGEMENT_URL = local.url }
      volumes      = ["router:/var/lib/netbird"]
      # The server is on the same host, behind its own public name.
      extra_hosts = ["${var.domain}:127.0.0.1"]
    }) if local.router },
  )

  compose = {
    name     = "netbird"
    services = local.services
    volumes  = { letsencrypt = {}, router = {} }
    networks = { netbird = { ipam = { config = [{ subnet = "172.30.0.0/24" }] } } }
  }

  routes = {
    dashboard = { rule = "Host(`${var.domain}`)", priority = 1, url = "http://dashboard:80" }
    backend   = { rule = "Host(`${var.domain}`) && (${local.backend_path})", priority = 100, url = "http://netbird-server:80" }
    grpc      = { rule = "Host(`${var.domain}`) && (${local.grpc_path})", priority = 100, url = "h2c://netbird-server:80" }
  }

  traefik = {
    http = {
      routers  = { for name, route in local.routes : name => { rule = route.rule, service = name, priority = route.priority, entryPoints = ["websecure"], tls = { certResolver = "acme" } } }
      services = { for name, route in local.routes : name => { loadBalancer = { servers = [{ url = route.url }] } } }
    }
  }

  config = {
    server = {
      listenAddress           = ":80"
      exposedAddress          = "${local.url}:443"
      stunPorts               = [3478]
      healthcheckAddress      = ":9000"
      logLevel                = "info"
      logFile                 = "console"
      authSecret              = var.secrets.relay_secret
      dataDir                 = "/var/lib/netbird"
      disableAnonymousMetrics = true
      disableGeoliteUpdate    = true
      auth = {
        issuer                     = "${local.url}/oauth2"
        signKeyRefreshEnabled      = true
        sessionCookieEncryptionKey = var.secrets.session_cookie_key
        dashboardRedirectURIs      = ["${local.url}/nb-auth", "${local.url}/nb-silent-auth"]
        cliRedirectURIs            = ["http://localhost:53000/"]
        # Without an owner the first visitor of the open port would become one.
        owner = { email = var.admin_email, password = var.admin_password_hash }
      }
      # Unset trustedPeers means any address may forge the client one.
      reverseProxy = { trustedHTTPProxies = ["${local.proxy_ip}/32"], trustedPeers = ["${local.proxy_ip}/32"] }
      store        = { engine = "sqlite", encryptionKey = var.secrets.store_encryption_key }
    }
  }

  dashboard_env = {
    NETBIRD_MGMT_API_ENDPOINT      = local.url
    NETBIRD_MGMT_GRPC_API_ENDPOINT = local.url
    AUTH_AUDIENCE                  = "netbird-dashboard"
    AUTH_CLIENT_ID                 = "netbird-dashboard"
    AUTH_CLIENT_SECRET             = ""
    AUTH_AUTHORITY                 = "${local.url}/oauth2"
    USE_AUTH0                      = "false"
    AUTH_SUPPORTED_SCOPES          = "openid profile email groups"
    AUTH_REDIRECT_URI              = "/nb-auth"
    AUTH_SILENT_REDIRECT_URI       = "/nb-silent-auth"
    NGINX_SSL_PORT                 = "443"
    LETSENCRYPT_DOMAIN             = "none"
  }

  restore_copy = try(var.restore.copy, null) == null ? "" : "RESTORE_COPY=${var.restore.copy}\n"

  # cloud-init never removes a file, so a read key of an earlier build on the same disk is removed here.
  runcmd = concat(
    local.restore ? [] : [["rm", "-f", "/etc/netbird/restore.env"]],
    [["/usr/local/sbin/netbird-install"]],
  )

  s3_env = join("\n", [
    "RCLONE_CONFIG=/dev/null",
    "RCLONE_S3_PROVIDER=Other",
    "RCLONE_S3_ENDPOINT=https://storage.${var.backup.region}.nebius.cloud",
    "RCLONE_S3_REGION=${var.backup.region}",
  ])

  secret_files = merge(
    {
      "/etc/netbird/config.yaml"       = yamlencode(local.config)
      "/etc/netbird/compose.yaml"      = yamlencode(local.compose)
      "/etc/netbird/traefik.yaml"      = yamlencode(local.traefik)
      "/etc/netbird/dashboard.env"     = join("", [for key, value in local.dashboard_env : "${key}=${value}\n"])
      "/etc/netbird/backup.conf"       = "BUCKET=${var.backup.bucket}\nRCLONE_IMAGE=${local.images.rclone}\n${local.restore_copy}"
      "/etc/netbird/backup.passphrase" = var.secrets.backup_passphrase
      "/etc/netbird/rclone.env"        = "${local.s3_env}\nRCLONE_S3_ACCESS_KEY_ID=${var.backup.access_key_id}\nRCLONE_S3_SECRET_ACCESS_KEY=${var.backup.secret_access_key}\n"
    },
    { for name in ["restore"] : "/etc/netbird/${name}.env" => "${local.s3_env}\nRCLONE_S3_ACCESS_KEY_ID=${var.restore.access_key_id}\nRCLONE_S3_SECRET_ACCESS_KEY=${var.restore.secret_access_key}\n" if local.restore },
    { for name in ["router"] : "/etc/netbird/${name}.env" => "NB_SETUP_KEY=${var.router_setup_key}\n" if local.router },
  )

  scripts = {
    "/usr/local/sbin/netbird-backup"  = file("${path.module}/files/backup.sh")
    "/usr/local/sbin/netbird-restore" = file("${path.module}/files/restore.sh")
    "/usr/local/sbin/netbird-install" = file("${path.module}/files/install.sh")
  }

  units = {
    "/etc/systemd/system/netbird-backup.service" = <<-EOT
      [Unit]
      Description=Copy of the NetBird databases to S3
      After=docker.service
      Requires=docker.service

      [Service]
      Type=oneshot
      ExecStart=/usr/local/sbin/netbird-backup
    EOT
    "/etc/systemd/system/netbird-backup.timer"   = <<-EOT
      [Unit]
      Description=NetBird copy every 6 hours

      [Timer]
      OnCalendar=*-*-* 00/6:00:00 UTC
      Persistent=true

      [Install]
      WantedBy=timers.target
    EOT
  }

  write_files = concat(
    [for path, content in local.secret_files : { path = path, permissions = "0600", content = content }],
    [for path, content in local.scripts : { path = path, permissions = "0755", content = content }],
    [for path, content in local.units : { path = path, permissions = "0644", content = content }],
  )
}
