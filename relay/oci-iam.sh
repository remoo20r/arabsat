#!/bin/bash
# Lets the relay servers start each other / create the free Arm server (no keys: Oracle "instance principal").
C=${OCI_TENANCY:?}
RULE="ALL {instance.compartment.id = '$C'}"
STM='["Allow dynamic-group arabesk-relays to manage instance-family in tenancy","Allow dynamic-group arabesk-relays to use virtual-network-family in tenancy"]'
if oci iam dynamic-group create --name arabesk-relays --description "Arabesk TV relay servers" --matching-rule "$RULE" >/dev/null 2>/tmp/dg.err; then
  echo ">>> dynamic group created (classic)"
elif grep -q "already exists\|AlreadyExists\|Conflict" /tmp/dg.err; then
  echo ">>> dynamic group already exists"
else
  # tenancies with Identity Domains: create it in the Default domain
  DOM=$(oci iam domain list -c "$C" --query "data[?\"display-name\"=='Default'].url | [0]" --raw-output)
  oci identity-domains dynamic-resource-group create --endpoint "$DOM" --display-name arabesk-relays \
    --description "Arabesk TV relay servers" --matching-rule "$RULE" \
    --schemas '["urn:ietf:params:scim:schemas:oracle:idcs:DynamicResourceGroup"]' >/dev/null 2>/tmp/dg2.err \
    && echo ">>> dynamic group created (Default domain)" || { grep -q "exists\|uniqueness" /tmp/dg2.err && echo ">>> dynamic group already exists" || { echo ">>> DG FAILED"; head -c 400 /tmp/dg2.err; }; }
  STM="[\"Allow dynamic-group 'Default'/'arabesk-relays' to manage instance-family in tenancy\",\"Allow dynamic-group 'Default'/'arabesk-relays' to use virtual-network-family in tenancy\"]"
fi
oci iam policy create -c "$C" --name arabesk-relays-policy --description "Arabesk TV relay servers" --statements "$STM" >/dev/null 2>/tmp/pol.err \
  && echo ">>> policy created" || { grep -q "exists\|Conflict" /tmp/pol.err && echo ">>> policy already exists" || { echo ">>> POLICY FAILED"; head -c 400 /tmp/pol.err; }; }
