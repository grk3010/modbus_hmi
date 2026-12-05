#!/bin/bash
# enable_local_host.sh
# Usage: ./enable_local_host.sh <ip_address>
# Example: ./enable_local_host.sh 172.16.1.1

IP_ADDR=${1:-172.16.1.1}

# Strictly validate IPv4 format to prevent nmcli / dnsmasq.conf directive injection
if ! [[ "$IP_ADDR" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
    echo "Error: Invalid IPv4 address format: $IP_ADDR" >&2
    exit 1
fi
for octet in "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" "${BASH_REMATCH[4]}"; do
    if (( 10#$octet > 255 )); then
        echo "Error: IPv4 octet out of range in: $IP_ADDR" >&2
        exit 1
    fi
done

# Extract the first 3 octets to form the subnet prefix
PREFIX="${BASH_REMATCH[1]}.${BASH_REMATCH[2]}.${BASH_REMATCH[3]}"

# Dynamically find the connection for eth0
CONN_UUID=$(nmcli -t -f UUID,DEVICE connection show | grep ":eth0$" | cut -d: -f1)
if [ -z "$CONN_UUID" ]; then
    CONN_UUID=$(nmcli -t -f UUID,TYPE,DEVICE connection show | grep ":802-3-ethernet:.*$" | head -n1 | cut -d: -f1)
fi
if [ -z "$CONN_UUID" ]; then
    nmcli connection add type ethernet ifname eth0 con-name eth0_local
    CONN_UUID=$(nmcli -t -f UUID,DEVICE connection show | grep ":eth0$" | head -n1 | cut -d: -f1)
fi

echo "Configuring eth0 static IP: $IP_ADDR via connection $CONN_UUID"
# Set static IP on eth0 for IO-Link Master network
nmcli connection modify "$CONN_UUID" ipv4.method manual ipv4.addresses "$IP_ADDR/24" ipv4.gateway ""
nmcli connection up "$CONN_UUID"

echo "Configuring dnsmasq with DHCP range: $PREFIX.100 - $PREFIX.200"
# Configure dnsmasq to serve the provided subnet
cat <<EOF > /etc/dnsmasq.conf
interface=eth0
bind-interfaces
dhcp-range=$PREFIX.100,$PREFIX.200,255.255.255.0,24h
EOF

# Restart and enable dnsmasq
systemctl restart dnsmasq
systemctl enable dnsmasq
