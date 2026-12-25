# Additional production trust anchors

`torgi.gov.ru` uses the Russian Trusted CA chain, which is not included in
Mozilla/certifi. The PEM certificates in this directory are the root and
issuing CAs published by Russian government infrastructure:

- instructions: https://www.gosuslugi.ru/crt
- root: https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt
- current RSA 2024 issuing CA from the certificate's AIA:
  http://nuc-cdp.digital.gov.ru/cdp/subca_ssl_rsa2024.crt

Expected SHA-256 fingerprints:

- root: `d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31`
- current RSA 2024 issuing CA: `2155785036c900dbb5f1bb2a1569c80c55595bd6bf94867a29bbddbc7d88a3f2`

The container adds these files to Debian's combined CA bundle. TLS verification
remains enabled; do not replace this with `verify=false` or an insecure download.

On 2026-12-06 the obsolete 2022 issuing CA was retired from the container
bundle: it expires on 2027-03-06 and no longer meets the 90-day certificate
maintenance threshold. The Russian root and current RSA 2024 issuer remain
installed. Before retirement, production TLS handshakes with hostname and
certificate verification succeeded for `torgi.gov.ru`, `nspd.gov.ru`,
`utp.sberbank-ast.ru`, and `www.sberbank-ast.ru` using a bundle with the old
issuer removed. Servers serving the old intermediate can still chain to the
unchanged root while their certificates remain valid.

## Missing GlobalSign intermediate on etp-profit.ru

On 2026-11-18 the provider's leaf certificate was valid for `*.etp-profit.ru`
but its TLS server omitted GlobalSign GCC R6 AlphaSSL CA 2025. Windows could
build the chain; the production Debian client failed with `unable to get
local issuer certificate`. The intermediate was downloaded over verified
HTTPS from its issuing CA, using the leaf's Authority Information Access URL:

- https://secure.globalsign.com/cacert/gsgccr6alphasslca2025.crt
- DER SHA-256: `a883559231f8388daf35ce41c8101040ae8fd9b656434247b9475af592cc08ca`
- Issuer: GlobalSign Root CA - R6, already present in the Debian root bundle.
- Valid until 2027-05-21 00:00:00 UTC; renew/remove this workaround when the
  provider fixes its served chain or changes issuer.

Before inclusion, `openssl verify -CAfile /etc/ssl/certs/ca-certificates.crt`
validated the intermediate in the existing production container. Loading it
alongside the existing root bundle gave HTTP 200 from `/lots` with hostname
verification and CERT_REQUIRED. No new root or disabled verification is used.

## Missing GlobalSign intermediate on www.akosta.info

Verified Windows chain identifies GlobalSign GCC R3 DV TLS CA 2020, issued by the existing GlobalSign Root CA R3. Official certificate: https://secure.globalsign.com/cacert/gsgccr3dvtlsca2020.crt (DER SHA-256 `762538439509c411c437d3c567563e1378671281fc4a1464add031870843676e`, expires 2029-03-18). The existing Debian CA bundle verified the intermediate; a temporary combined bundle returned HTTP 200 on the named public listing and 404 for robots.txt with full TLS and hostname validation. No new root or disabled validation.
