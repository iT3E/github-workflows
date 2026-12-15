# Fixture for actions/terraform in self-test.yaml: a plan that holds only
# an import with no action, so changes must be true and the apply must run.
# random_string imports from its value with no network call; the value is
# an example.
terraform {
  required_version = ">= 1.7"

  required_providers {
    random = {
      source  = "hashicorp/random"
      version = "3.7.2"
    }
  }
}

import {
  to = random_string.example
  id = "exampleimportedv"
}

resource "random_string" "example" {
  length = 16
}
