package provider

import (
	"context"
	"errors"

	"github.com/nebius/gosdk/serviceerror"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func serviceDetails(err error) []serviceerror.Detail {
	var wrapped *serviceerror.Error
	if errors.As(err, &wrapped) {
		return wrapped.Details
	}
	return nil
}

// isCapacity means no capacity or quota; retrying such a request is pointless.
func isCapacity(err error) bool {
	for _, detail := range serviceDetails(err) {
		if detail.Proto().GetNotEnoughResources() != nil || detail.Proto().GetQuotaFailure() != nil {
			return true
		}
	}
	return false
}

func isAlreadyExists(err error) bool {
	for _, detail := range serviceDetails(err) {
		if detail.Proto().GetResourceAlreadyExists() != nil {
			return true
		}
	}
	return status.Code(err) == codes.AlreadyExists
}

func isNotFound(err error) bool { return status.Code(err) == codes.NotFound }

func isTransient(err error) bool {
	switch status.Code(err) {
	case codes.Unavailable, codes.DeadlineExceeded:
		return true
	}
	return errors.Is(err, context.DeadlineExceeded)
}

// errorCodes returns only codes: the API error text may contain part of the request.
func errorCodes(err error) []string {
	result := []string{status.Code(err).String()}
	for _, detail := range serviceDetails(err) {
		result = append(result, detail.Code())
	}
	return result
}
