//go:build linux

package queue

import (
	"context"
	"log"
	"net"
	"net/http"
	"syscall"
	"time"
)

func boundClient(client *http.Client, r Route) *http.Client {
	if r == (Route{}) {
		return client
	}
	tr := client.Transport.(*http.Transport).Clone()
	d := net.Dialer{Timeout: 15 * time.Second, KeepAlive: 30 * time.Second}
	if r.Address != "" {
		d.LocalAddr = &net.TCPAddr{IP: net.ParseIP(r.Address)}
	}
	if r.Device != "" {
		d.Control = func(_, _ string, c syscall.RawConn) error {
			var err error
			if e := c.Control(func(fd uintptr) {
				err = syscall.SetsockoptString(int(fd), syscall.SOL_SOCKET, syscall.SO_BINDTODEVICE, r.Device)
			}); e != nil {
				return e
			}
			return err
		}
	}
	tr.DialContext = func(ctx context.Context, network, address string) (net.Conn, error) {
		if r.Address != "" {
			if net.ParseIP(r.Address).To4() != nil {
				network = "tcp4"
			} else {
				network = "tcp6"
			}
		}
		conn, err := d.DialContext(ctx, network, address)
		if err == nil {
			log.Printf("UMD download local=%s device=%s", conn.LocalAddr(), r.Device)
		}
		return conn, err
	}
	copy := *client
	copy.Transport = tr
	return &copy
}
