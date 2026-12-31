package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const (
	metadataURL    = "http://169.254.169.254"
	tokenPath      = "/latest/api/token"
	documentPath   = "/origin/v1/network"
	tokenTTLHeader = "X-Origincloud-Metadata-Token-TTL-Seconds"
	tokenHeader    = "X-Origincloud-Metadata-Token"
	maxAnswer      = 1 << 20
)

// errNoDocument is a 404: the platform has no network document, or the
// interface asked through is not the primary.
var errNoDocument = errors.New("the metadata service has no " + documentPath + " (404)")

type metadata struct {
	url    string
	client *http.Client
}

func newMetadata(url string) *metadata {
	return &metadata{url: url, client: &http.Client{
		Timeout: 5 * time.Second,
		// A connection must not outlive the configuration it was made with.
		Transport: &http.Transport{DisableKeepAlives: true},
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}}
}

// fetch reads the document, with a session token of its own.
func (m *metadata) fetch(ctx context.Context) ([]byte, error) {
	token, err := m.ask(ctx, http.MethodPut, tokenPath, tokenTTLHeader, "60")
	if err != nil {
		return nil, fmt.Errorf("no session token: %w", err)
	}
	return m.ask(ctx, http.MethodGet, documentPath, tokenHeader, strings.TrimSpace(string(token)))
}

func (m *metadata) ask(ctx context.Context, method, path, header, value string) ([]byte, error) {
	request, err := http.NewRequestWithContext(ctx, method, m.url+path, nil)
	if err != nil {
		return nil, err
	}
	request.Header.Set(header, value)
	response, err := m.client.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode == http.StatusNotFound && path == documentPath {
		return nil, errNoDocument
	}
	if response.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("the metadata service answers %d for %s", response.StatusCode, path)
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, maxAnswer+1))
	if err == nil && len(body) > maxAnswer {
		err = fmt.Errorf("the answer for %s is too large", path)
	}
	return body, err
}
