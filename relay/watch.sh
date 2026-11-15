#!/bin/bash
# Runs every 5 minutes as root on each relay server (Oracle "instance principal" auth, no keys stored).
#  - starts any of our relay servers that Oracle stopped
#  - keeps trying to create the big free Arm server (2 OCPU / 12 GB) until it exists
#  - writes the Arm server's address to /var/lib/arabesk-relay/peer so the small server sends videos there
# Only Always Free shapes are ever requested; the account is Free Tier, so nothing can be charged.
export PATH=/opt/oci/bin:$PATH OCI_CLI_AUTH=instance_principal SUPPRESS_LABEL_WARNING=True
command -v oci >/dev/null || exit 0
exec 9>/run/relay-watch.lock; flock -n 9 || exit 0
MD=http://169.254.169.254/opc/v2
H="Authorization: Bearer Oracle"
C=$(curl -fs -H "$H" $MD/instance/compartmentId) || exit 0
R=$(curl -fs -H "$H" $MD/instance/canonicalRegionName)
SELF=$(curl -fs -H "$H" $MD/instance/id)
SUB=$(curl -fs -H "$H" $MD/vnics/ | python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["subnetCidrBlock"])' 2>/dev/null)
ST=/var/lib/arabesk-relay; mkdir -p $ST
o() { timeout 120 oci --region "$R" --no-retry "$@" 2>>$ST/watch.err; }
echo "$(date -u +%m-%d\ %H:%M) run C=${C:0:30}" >> $ST/watch.log
LIST=$(o compute instance list -c "$C" --all --query 'data[?starts_with("display-name",`arabesk-relay`) && "lifecycle-state"!=`TERMINATED`].{id:id,s:"lifecycle-state",sh:shape}' --output json)
[ -z "$LIST" ] && LIST='[]'
# 1) restart anything Oracle stopped
echo "$LIST" | python3 -c 'import json,sys;[print(x["id"]) for x in json.load(sys.stdin) if x["s"]=="STOPPED"]' | while read -r ID; do
  o compute instance action --instance-id "$ID" --action START >/dev/null && echo "$(date) started $ID" >> $ST/watch.log
done
# 2) the Arm server
ARM=$(echo "$LIST" | python3 -c 'import json,sys;l=[x["id"] for x in json.load(sys.stdin) if x["sh"]=="VM.Standard.A1.Flex"];print(l[0] if l else "")')
if [ -z "$ARM" ]; then
  SUBID=$(o compute instance list-vnics --instance-id "$SELF" --query 'data[0]."subnet-id"' --raw-output)
  IMG=$(o compute image list -c "$C" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" --shape VM.Standard.A1.Flex --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
  curl -fsSL https://raw.githubusercontent.com/remoo20r/arabsat/main/relay/install.sh -o $ST/install.sh
  ADS=$(o iam availability-domain list -c "$C" --query 'data[].name' --raw-output | tr -d '[]", ' | grep -v '^$')
  echo "$(date -u +%m-%d\ %H:%M) no Arm server yet; trying: $(echo $ADS | tr ' ' ',') img=${IMG:0:25}" >> $ST/watch.log
  for AD in $ADS; do
    ID=$(o compute instance launch -c "$C" --availability-domain "$AD" --shape VM.Standard.A1.Flex --shape-config '{"ocpus":2,"memoryInGBs":12}' \
      --image-id "$IMG" --subnet-id "$SUBID" --assign-public-ip true --display-name arabesk-relay-arm \
      --boot-volume-size-in-gbs 50 --user-data-file $ST/install.sh --query 'data.id' --raw-output)
    if [ -n "$ID" ] && [ "$ID" != "null" ]; then echo "$(date) created Arm server $ID in $AD" >> $ST/watch.log; ARM=$ID; break; fi
    echo "   ${AD##*:}: $(grep -o '"message": "[^"]*"' $ST/watch.err | tail -1)" >> $ST/watch.log
  done
fi
# 3) tell the relay where the Arm server is
if [ -n "$ARM" ] && [ "$ARM" != "$SELF" ]; then
  IP=$(o compute instance list-vnics --instance-id "$ARM" --query 'data[0]."public-ip"' --raw-output)
  [ -n "$IP" ] && [ "$IP" != "null" ] && echo "https://${IP//./-}.sslip.io" > $ST/peer.tmp && mv $ST/peer.tmp $ST/peer
else
  rm -f $ST/peer
fi
tail -n 200 $ST/watch.log > $ST/watch.log.tmp && mv $ST/watch.log.tmp $ST/watch.log
tail -c 20000 $ST/watch.err > $ST/watch.err.tmp 2>/dev/null && mv $ST/watch.err.tmp $ST/watch.err
