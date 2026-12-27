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

// isCapacity означає брак місць або квоти; повторювати такий запит немає сенсу.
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

// errorCodes повертає лише коди: текст помилки API може містити частину запиту.
func errorCodes(err error) []string {
	result := []string{status.Code(err).String()}
	for _, detail := range serviceDetails(err) {
		result = append(result, detail.Code())
	}
	return result
}
