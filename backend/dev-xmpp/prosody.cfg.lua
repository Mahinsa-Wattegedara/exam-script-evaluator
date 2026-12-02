admins = {}

modules_enabled = {
    "roster";
    "saslauth";
    "tls";
    "disco";
    "ping";
    "register";
}

allow_registration = true
c2s_require_encryption = false
s2s_require_encryption = false

VirtualHost "localhost"
