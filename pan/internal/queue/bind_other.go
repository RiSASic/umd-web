//go:build !linux

package queue

import "net/http"

func boundClient(client *http.Client, r Route) *http.Client { return client }
