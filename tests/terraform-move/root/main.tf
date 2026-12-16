# The root of the local-apply self-test: the default local backend is its
# key, so the copy lands in terraform.tfstate here.
terraform {
  required_version = ">= 1.11"
}

resource "terraform_data" "example" {
  input = "example"
}
