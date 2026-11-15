#!/bin/bash
# Paste into Oracle Cloud Shell:  curl -s https://raw.githubusercontent.com/remoo20r/arabsat/main/relay/oci-setup.sh | bash
# Creates ONLY Always Free resources: a network with ports 80/443 open and one Ampere A1 server
# (2 OCPU / 12 GB, the whole free Arm allowance), falling back to the free AMD micro if Arm has no room.
set -u
C=${OCI_TENANCY:?no tenancy}
R=${OCI_REGION:-us-ashburn-1}
q() { oci "$@" --region "$R" 2>/tmp/oci.err; }
say() { echo ">>> $*"; }
VCN=$(q network vcn list -c "$C" --display-name arabesk-relay-net --query 'data[0].id' --raw-output)
if [ -z "$VCN" ] || [ "$VCN" = "null" ]; then
  VCN=$(q network vcn create -c "$C" --cidr-block 10.20.0.0/16 --display-name arabesk-relay-net --dns-label arabeskrelay --wait-for-state AVAILABLE --query 'data.id' --raw-output)
fi
say "network $VCN"
IGW=$(q network internet-gateway list -c "$C" --vcn-id "$VCN" --query 'data[0].id' --raw-output)
if [ -z "$IGW" ] || [ "$IGW" = "null" ]; then
  IGW=$(q network internet-gateway create -c "$C" --vcn-id "$VCN" --is-enabled true --display-name arabesk-igw --wait-for-state AVAILABLE --query 'data.id' --raw-output)
fi
RT=$(q network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)
q network route-table update --rt-id "$RT" --force --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null
SL=$(q network vcn get --vcn-id "$VCN" --query 'data."default-security-list-id"' --raw-output)
q network security-list update --security-list-id "$SL" --force \
  --ingress-security-rules '[{"protocol":"6","source":"0.0.0.0/0","tcpOptions":{"destinationPortRange":{"min":22,"max":22}}},{"protocol":"6","source":"0.0.0.0/0","tcpOptions":{"destinationPortRange":{"min":80,"max":80}}},{"protocol":"6","source":"0.0.0.0/0","tcpOptions":{"destinationPortRange":{"min":443,"max":443}}}]' \
  --egress-security-rules '[{"protocol":"all","destination":"0.0.0.0/0"}]' >/dev/null
SUB=$(q network subnet list -c "$C" --vcn-id "$VCN" --query 'data[0].id' --raw-output)
if [ -z "$SUB" ] || [ "$SUB" = "null" ]; then
  SUB=$(q network subnet create -c "$C" --vcn-id "$VCN" --cidr-block 10.20.1.0/24 --display-name arabesk-relay-sub --dns-label relay --wait-for-state AVAILABLE --query 'data.id' --raw-output)
fi
say "subnet $SUB"
curl -fsSL https://raw.githubusercontent.com/remoo20r/arabsat/main/relay/install.sh -o /tmp/install.sh
EXIST=$(q compute instance list -c "$C" --display-name arabesk-relay --lifecycle-state RUNNING --query 'data[0].id' --raw-output)
if [ -n "$EXIST" ] && [ "$EXIST" != "null" ]; then say "server already exists $EXIST"; ID=$EXIST; else
ADS=$(q iam availability-domain list -c "$C" --query 'data[].name' --raw-output | tr -d '[]", ' | grep -v '^$')
ID=""
for SHAPE in VM.Standard.A1.Flex VM.Standard.E2.1.Micro; do
  IMG=$(q compute image list -c "$C" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" --shape "$SHAPE" --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
  CFG=""; [ "$SHAPE" = "VM.Standard.A1.Flex" ] && CFG='--shape-config {"ocpus":2,"memoryInGBs":12}'
  for AD in $ADS; do
    say "trying $SHAPE in $AD"
    ID=$(q compute instance launch -c "$C" --availability-domain "$AD" --shape "$SHAPE" $CFG \
      --image-id "$IMG" --subnet-id "$SUB" --assign-public-ip true --display-name arabesk-relay \
      --boot-volume-size-in-gbs 50 --user-data-file /tmp/install.sh --query 'data.id' --raw-output)
    [ -n "$ID" ] && [ "$ID" != "null" ] && break 2
    grep -o '"message": "[^"]*"' /tmp/oci.err | head -1
    ID=""
  done
done
fi
[ -z "$ID" ] && { say "NO FREE CAPACITY RIGHT NOW - run again later"; exit 1; }
say "server $ID - waiting for it to start"
q compute instance get --instance-id "$ID" --wait-for-state RUNNING --max-wait-seconds 600 >/dev/null
sleep 20
IP=$(q compute instance list-vnics --instance-id "$ID" --query 'data[0]."public-ip"' --raw-output)
SH=$(q compute instance get --instance-id "$ID" --query 'data.shape' --raw-output)
say "DONE shape=$SH ip=$IP url=https://${IP//./-}.sslip.io/health"
